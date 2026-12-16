// Rede da "loja" simulada: o jogo exige um IP 192.168.112.11-20 com gateway 192.168.112.254
// (o "content router" da Namco). Só o jogo enxerga isso; rotas reais do sistema não são alteradas.
#include <winsock2.h>
#include <ws2tcpip.h>
#include "hook.h"
#include <iphlpapi.h>
#include <string.h>

static char ip_str[16] = "192.168.112.11", gw_str[16] = "192.168.112.254";

static DWORD WINAPI h_GetAdaptersInfo(PIP_ADAPTER_INFO ai, PULONG len) {
    if (!len) return ERROR_INVALID_PARAMETER;
    if (!ai || *len < sizeof(IP_ADAPTER_INFO)) { *len = sizeof(IP_ADAPTER_INFO); return ERROR_BUFFER_OVERFLOW; }
    memset(ai, 0, sizeof *ai);
    strcpy(ai->AdapterName, "{4D36E972-E325-11CE-BFC1-08002BE10318}");
    strcpy(ai->Description, "MKDX virtual LAN");
    ai->AddressLength = 6;
    static const BYTE mac[6] = { 0x00, 0x1E, 0x8C, 0x4B, 0x10, 0x11 };
    memcpy(ai->Address, mac, 6);
    ai->Index = 1;
    ai->Type = MIB_IF_TYPE_ETHERNET;
    strcpy(ai->IpAddressList.IpAddress.String, ip_str);
    strcpy(ai->IpAddressList.IpMask.String, "255.255.255.0");
    strcpy(ai->GatewayList.IpAddress.String, gw_str);
    strcpy(ai->GatewayList.IpMask.String, "255.255.255.255");
    static int n; if (n++ < 2) hlog("GetAdaptersInfo -> IP %s gateway %s", ip_str, gw_str);
    return NO_ERROR;
}

typedef struct { ULONG Address, Status, RoundTripTime; USHORT DataSize, Reserved; void *Data; UCHAR opt[8]; } ECHO_REPLY32;
static HANDLE WINAPI h_IcmpCreateFile(void) { return (HANDLE)(uintptr_t)0x1C3F0001; }
static BOOL WINAPI h_IcmpCloseHandle(HANDLE h) { return TRUE; }
static DWORD WINAPI h_IcmpSendEcho(HANDLE h, ULONG dest, LPVOID req, WORD reqsz, void *opt, LPVOID reply, DWORD replysz, DWORD timeout) {
    if (!reply || replysz < sizeof(ECHO_REPLY32)) return 0;
    ECHO_REPLY32 *r = reply;
    memset(r, 0, sizeof *r);
    r->Address = dest; r->Status = 0; r->RoundTripTime = 1;
    r->DataSize = reqsz; r->Data = (uint8_t*)reply + sizeof *r;
    if (req && reqsz && sizeof *r + reqsz <= replysz) memcpy(r->Data, req, reqsz);
    r->opt[0] = 64; // TTL
    return 1;
}
static BOOL WINAPI h_GetRTTAndHopCount(ULONG ip, PULONG hops, ULONG maxhops, PULONG rtt) {
    if (hops) *hops = 1;
    if (rtt) *rtt = 1;
    return TRUE;
}
static DWORD WINAPI h_SetIpForwardEntry(void *r) { return NO_ERROR; }
static DWORD WINAPI h_DeleteIpForwardEntry(void *r) { return NO_ERROR; }

// SIO_GET_INTERFACE_LIST: uma interface "de loja" (IFF_UP|IFF_BROADCAST)
typedef struct { ULONG flags; struct sockaddr_in addr; char pad1[8]; struct sockaddr_in bcast; char pad2[8]; struct sockaddr_in mask; char pad3[8]; } IFINFO;
static int (WSAAPI *o_WSAIoctl)(SOCKET, DWORD, LPVOID, DWORD, LPVOID, DWORD, LPDWORD, LPWSAOVERLAPPED, LPWSAOVERLAPPED_COMPLETION_ROUTINE);
static int WSAAPI h_WSAIoctl(SOCKET s, DWORD code, LPVOID in, DWORD inl, LPVOID out, DWORD outl, LPDWORD ret, LPWSAOVERLAPPED ov, LPWSAOVERLAPPED_COMPLETION_ROUTINE cr) {
    if (code == 0x4004747F && out && outl >= sizeof(IFINFO)) {
        IFINFO *f = out; memset(f, 0, sizeof *f);
        f->flags = 1 | 2;
        f->addr.sin_family = f->bcast.sin_family = f->mask.sin_family = AF_INET;
        f->addr.sin_addr.s_addr = inet_addr(ip_str);
        f->mask.sin_addr.s_addr = inet_addr("255.255.255.0");
        f->bcast.sin_addr.s_addr = (f->addr.sin_addr.s_addr & f->mask.sin_addr.s_addr) | ~f->mask.sin_addr.s_addr;
        if (ret) *ret = sizeof *f;
        static int n; if (n++ < 2) hlog("WSAIoctl(SIO_GET_INTERFACE_LIST) -> %s", ip_str);
        return 0;
    }
    return o_WSAIoctl(s, code, in, inl, out, outl, ret, ov, cr);
}

// ---------------------------------------------------------------- servidor do jogo -> servidor local
// O jogo fala HTTPS (POST JSON) com o servidor ALL.Net da Namco. Aqui toda conexão WinHTTP do exe é
// redirecionada para o servidor local (mkdx_server.py) em http://127.0.0.1:<porta>; nada sai da máquina.
#include <winhttp.h>
static wchar_t srv_host[64] = L"127.0.0.1";
static INTERNET_PORT srv_port = 9201;
static HINTERNET (WINAPI *o_WinHttpConnect)(HINTERNET, LPCWSTR, INTERNET_PORT, DWORD);
static HINTERNET (WINAPI *o_WinHttpOpenRequest)(HINTERNET, LPCWSTR, LPCWSTR, LPCWSTR, LPCWSTR, LPCWSTR *, DWORD);
static BOOL (WINAPI *o_WinHttpSetOption)(HINTERNET, DWORD, LPVOID, DWORD);
static HINTERNET WINAPI h_WinHttpConnect(HINTERNET s, LPCWSTR host, INTERNET_PORT port, DWORD r) {
    hlog("WinHttpConnect %ls:%u -> %ls:%u", host ? host : L"?", port, srv_host, srv_port);
    return o_WinHttpConnect(s, srv_host, srv_port, r);
}
static HINTERNET WINAPI h_WinHttpOpenRequest(HINTERNET c, LPCWSTR verb, LPCWSTR obj, LPCWSTR ver, LPCWSTR ref, LPCWSTR *acc, DWORD flags) {
    hlog("HTTP %ls %ls", verb ? verb : L"GET", obj ? obj : L"/");
    return o_WinHttpOpenRequest(c, verb, obj, ver, ref, acc, flags & ~WINHTTP_FLAG_SECURE);
}
static BOOL WINAPI h_WinHttpSetOption(HINTERNET h, DWORD opt, LPVOID buf, DWORD len) {
    BOOL r = o_WinHttpSetOption(h, opt, buf, len);
    if (!r) { hlog("WinHttpSetOption(%lu) falhou (%lu) - ignorado (conexao local sem TLS)", opt, GetLastError()); SetLastError(0); return TRUE; }
    return r;
}
// No Windows os callbacks assíncronos do WinHTTP chegam numa thread de trabalho, depois que a função
// que os disparou retornou. O winhttp do Wine entrega muitos deles de forma síncrona, DENTRO da chamada
// (WinHttpSendRequest/ReceiveResponse/ReadData). O jogo atualiza o estado da requisição logo depois dessas
// chamadas, então com o Wine ele vê a resposta "antes da hora" e marca erro ou trava em SEND_WAIT.
// Solução: todos os callbacks vão para uma fila e uma thread própria os entrega em ordem, um pouco depois.
static WINHTTP_STATUS_CALLBACK game_cb;
static WINHTTP_STATUS_CALLBACK (WINAPI *o_WinHttpSetStatusCallback)(HINTERNET, WINHTTP_STATUS_CALLBACK, DWORD, DWORD_PTR);
typedef struct cbq { struct cbq *next; HINTERNET h; DWORD_PTR ctx; DWORD st; LPVOID info; DWORD len; uint8_t copy[32]; } cbq;
static cbq *q_head, *q_tail;
static CRITICAL_SECTION q_cs; static HANDLE q_ev; static volatile LONG q_init;
static DWORD WINAPI cb_dispatch(LPVOID p) {
    for (;;) {
        WaitForSingleObject(q_ev, INFINITE);
        Sleep(2);   // deixa o jogo terminar o que fazia depois da chamada ao WinHTTP
        for (;;) {
            EnterCriticalSection(&q_cs);
            cbq *q = q_head;
            if (q) { q_head = q->next; if (!q_head) q_tail = NULL; }
            LeaveCriticalSection(&q_cs);
            if (!q) break;
            if (q->info == (LPVOID)1) q->info = q->copy;
            if (game_cb) game_cb(q->h, q->ctx, q->st, q->info, q->len);
            free(q);
        }
    }
    return 0;
}
static void CALLBACK cb_filter(HINTERNET h, DWORD_PTR ctx, DWORD st, LPVOID info, DWORD len) {
    static int logged;
    if (logged < 300 && cfg_int("Banapass", "LogHttpCallbacks", 0)) { logged++; hlog("cb %p st=%08lx len=%lu", h, st, len); }
    cbq *q = calloc(1, sizeof *q);
    q->h = h; q->ctx = ctx; q->st = st; q->len = len; q->info = info;
    // dados pequenos apontados por info (status, resultado) vivem na pilha do winhttp: copiar.
    // Em READ_COMPLETE, info é o buffer do próprio jogo: manter o ponteiro.
    if (info && st != WINHTTP_CALLBACK_STATUS_READ_COMPLETE && len && len <= sizeof q->copy) {
        memcpy(q->copy, info, len); q->info = (LPVOID)1;
    } else if (info && st == WINHTTP_CALLBACK_STATUS_REQUEST_ERROR) {
        memcpy(q->copy, info, sizeof(WINHTTP_ASYNC_RESULT)); q->info = (LPVOID)1;
    }
    EnterCriticalSection(&q_cs);
    if (q_tail) q_tail->next = q; else q_head = q;
    q_tail = q;
    LeaveCriticalSection(&q_cs);
    SetEvent(q_ev);
}
static void cb_init(void) {
    if (InterlockedExchange(&q_init, 1)) return;
    InitializeCriticalSection(&q_cs);
    q_ev = CreateEventA(NULL, FALSE, FALSE, NULL);
    CloseHandle(CreateThread(NULL, 0, cb_dispatch, NULL, 0, NULL));
}
static WINHTTP_STATUS_CALLBACK WINAPI h_WinHttpSetStatusCallback(HINTERNET h, WINHTTP_STATUS_CALLBACK cb, DWORD flags, DWORD_PTR r) {
    if (cb && cb != (WINHTTP_STATUS_CALLBACK)(LONG_PTR)-1) { cb_init(); game_cb = cb; cb = cb_filter; }
    return o_WinHttpSetStatusCallback(h, cb, flags, r);
}
static void http_hooks(HMODULE exe) {
    if (!cfg_int("Banapass", "Enabled", 1)) return;
    char h[64]; GetPrivateProfileStringA("Banapass", "ServerHost", "127.0.0.1", h, sizeof h, g_ini);
    MultiByteToWideChar(CP_ACP, 0, h, -1, srv_host, 64);
    srv_port = (INTERNET_PORT)cfg_int("Banapass", "ServerPort", 9201);
    iat_hook(exe, "WINHTTP.dll", "WinHttpConnect", (void*)h_WinHttpConnect, (void**)&o_WinHttpConnect);
    iat_hook(exe, "WINHTTP.dll", "WinHttpOpenRequest", (void*)h_WinHttpOpenRequest, (void**)&o_WinHttpOpenRequest);
    iat_hook(exe, "WINHTTP.dll", "WinHttpSetOption", (void*)h_WinHttpSetOption, (void**)&o_WinHttpSetOption);
    iat_hook(exe, "WINHTTP.dll", "WinHttpSetStatusCallback", (void*)h_WinHttpSetStatusCallback, (void**)&o_WinHttpSetStatusCallback);
    hlog("servidor do jogo redirecionado para http://%s:%u", h, srv_port);
}

// O ALL.NetCheck procura o roteador da loja pelos nomes "tenporouter.loc"/"mobirouter.loc".
static int (WSAAPI *o_getaddrinfo)(PCSTR, PCSTR, const ADDRINFOA *, PADDRINFOA *);
static int WSAAPI h_getaddrinfo(PCSTR node, PCSTR svc, const ADDRINFOA *hints, PADDRINFOA *res) {
    if (node && (!_stricmp(node, "tenporouter.loc") || !_stricmp(node, "mobirouter.loc"))) {
        static int n; if (n++ < 2) hlog("getaddrinfo(%s) -> %s", node, gw_str);
        node = gw_str;
    }
    return o_getaddrinfo(node, svc, hints, res);
}

void net_hooks(HMODULE exe) {
    http_hooks(exe);
    if (!cfg_int("General", "FakeStoreNetwork", 1)) return;
    GetPrivateProfileStringA("Network", "IP", "192.168.112.11", ip_str, sizeof ip_str, g_ini);
    GetPrivateProfileStringA("Network", "Gateway", "192.168.112.254", gw_str, sizeof gw_str, g_ini);
    // Online seat launcher (agdx/world.py): per-launch seat IP/gateway override the INI.
    { char e[64]; if (GetEnvironmentVariableA("MKDX_NETWORK_IP", e, sizeof e) > 0 && e[0]) lstrcpynA(ip_str, e, sizeof ip_str); }
    { char e[64]; if (GetEnvironmentVariableA("MKDX_NETWORK_GATEWAY", e, sizeof e) > 0 && e[0]) lstrcpynA(gw_str, e, sizeof gw_str); }
    void *dummy;
#define N(fn) dummy = NULL; iat_hook(exe, "IPHLPAPI.DLL", #fn, (void*)h_##fn, &dummy)
    N(GetAdaptersInfo); N(IcmpCreateFile); N(IcmpCloseHandle); N(IcmpSendEcho);
    N(GetRTTAndHopCount); N(SetIpForwardEntry); N(DeleteIpForwardEntry);
#undef N
    iat_hook(exe, "WS2_32.dll", "getaddrinfo", (void*)h_getaddrinfo, (void**)&o_getaddrinfo);
    iat_hook(exe, "WS2_32.dll", "WSAIoctl", (void*)h_WSAIoctl, (void**)&o_WSAIoctl);
    hlog("rede da loja simulada: %s / %s", ip_str, gw_str);
}
