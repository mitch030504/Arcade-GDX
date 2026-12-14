// Emulador de placa JVS (namco NA-JV) para Mario Kart Arcade GP DX.
#include "hook.h"
#include <string.h>

static CRITICAL_SECTION cs;
static int cs_init;
static uint8_t rx[1024]; static int rx_len;        // bytes recebidos do jogo ainda não processados
static uint8_t tx[4096]; static int tx_len, tx_pos; // resposta pendente para o jogo ler
static uint8_t last_resp[1024]; static int last_resp_len;
static int addr;               // endereço atribuído (0 = nenhum)
static uint16_t coins[2];
volatile LONG g_coin_events;   // moedas inseridas (bngrw.c abre a janela do Banapass depois de uma)
static int coin_prev[2];
static int log_count;

static const char *ID_STR = "namco ltd.;NA-JV;Ver4.00;JPN,Multipurpose";

static void lock(void) { if (!cs_init) { InitializeCriticalSection(&cs); cs_init = 1; } EnterCriticalSection(&cs); }
static void unlock(void) { LeaveCriticalSection(&cs); }

void jvs_reset(void) { lock(); rx_len = tx_len = tx_pos = 0; addr = 0; unlock(); }
void jvs_purge(DWORD f) { lock(); if (f & PURGE_RXCLEAR) { tx_len = tx_pos = 0; } if (f & PURGE_TXCLEAR) rx_len = 0; unlock(); }

static void tx_byte_raw(uint8_t b) { if (tx_len < (int)sizeof tx) tx[tx_len++] = b; }
static void tx_byte_esc(uint8_t b) { if (b == 0xE0 || b == 0xD0) { tx_byte_raw(0xD0); tx_byte_raw(b - 1); } else tx_byte_raw(b); }

static void send_packet(const uint8_t *payload, int n) {
    // payload = status + relatórios. Pacote: E0 00 len payload sum
    uint8_t len = (uint8_t)(n + 1);
    uint8_t sum = 0x00 + len;
    tx_byte_raw(0xE0);
    tx_byte_esc(0x00);
    tx_byte_esc(len);
    for (int i = 0; i < n; i++) { tx_byte_esc(payload[i]); sum += payload[i]; }
    tx_byte_esc(sum);
    memcpy(last_resp, payload, n); last_resp_len = n;
}

static void hexlog(const char *pfx, const uint8_t *d, int n) {
    if (log_count > 400) return;
    char b[1024]; int o = 0;
    for (int i = 0; i < n && o < (int)sizeof b - 4; i++) o += sprintf(b + o, "%02X ", d[i]);
    hlog("%s %s", pfx, b);
}

static void process(const uint8_t *p, int n) {
    // p = dest, len, data..., (sum já removido)
    uint8_t dest = p[0];
    const uint8_t *d = p + 2; int dn = n - 2;
    if (dest != 0xFF && (addr == 0 || dest != addr)) return;
    input_state in; input_poll(&in);
    uint8_t out[1024]; int o = 0;
    out[o++] = 0x01; // status normal
    int i = 0, respond = 1, unknown = 0;
    int verbose = log_count < 60;
    while (i < dn) {
        uint8_t c = d[i++];
        switch (c) {
        case 0xF0: // reset
            i++; addr = 0; respond = 0; if (verbose) hlog("JVS: reset");
            break;
        case 0xF1: // set address
            addr = d[i++]; out[o++] = 1; hlog("JVS: endereco = %d", addr);
            break;
        case 0xF2: i++; out[o++] = 1; break;
        case 0x10: out[o++] = 1; strcpy((char*)out + o, ID_STR); o += strlen(ID_STR) + 1; break;
        case 0x11: out[o++] = 1; out[o++] = 0x13; break;
        case 0x12: out[o++] = 1; out[o++] = 0x30; break;
        case 0x13: out[o++] = 1; out[o++] = 0x10; break;
        case 0x14: {
            // 16 chaves por jogador: com 12 o jogo ignorava 1.3..1.0, onde fica o botao Mario (1.1)
            uint8_t feat[] = { 0x01,2,16,0, 0x02,2,0,0, 0x03,8,16,0, 0x12,18,0,0, 0x00 };
            feat[2] = (uint8_t)cfg_int("General", "JvsSwitches", 16);
            out[o++] = 1; memcpy(out + o, feat, sizeof feat); o += sizeof feat; break;
        }
        case 0x15: while (i < dn && d[i]) i++; i++; out[o++] = 1; break;
        case 0x20: {
            int pl = d[i++], by = d[i++];
            out[o++] = 1;
            out[o++] = in.test ? 0x80 : 0;
            for (int k = 0; k < pl; k++) for (int j = 0; j < by; j++) {
                uint8_t v = 0;
                if (j < 2) v = k == 0 ? in.p1[j] : k == 1 ? in.p2[j] : 0;
                if (j == 0 && k == 0 && in.service) v |= 0x40;
                out[o++] = v;
            }
            break;
        }
        case 0x21: {
            int sl = d[i++];
            out[o++] = 1;
            for (int k = 0; k < sl; k++) {
                if (k < 2) {
                    int now = k == 0 ? in.coin1 : in.coin2;
                    if (now && !coin_prev[k]) { coins[k]++; InterlockedIncrement(&g_coin_events); }
                    coin_prev[k] = now;
                }
                uint16_t c2 = k < 2 ? coins[k] : 0;
                out[o++] = (c2 >> 8) & 0x3F; out[o++] = c2 & 0xFF;
            }
            break;
        }
        case 0x22: {
            int ch = d[i++];
            out[o++] = 1;
            for (int k = 0; k < ch; k++) { uint16_t v = k < 8 ? in.analog[k] : 0x7FFF; out[o++] = v >> 8; out[o++] = v & 0xFF; }
            break;
        }
        case 0x23: { int ch = d[i++]; out[o++] = 1; for (int k = 0; k < ch; k++) { out[o++] = 0; out[o++] = 0; } break; }
        case 0x24: out[o++] = 1; out[o++] = 0; break;
        case 0x25: i++; out[o++] = 1; memset(out + o, 0, 4); o += 4; break;
        case 0x26: { int by = d[i++]; out[o++] = 1; memset(out + o, 0, by); o += by; break; }
        case 0x2E: i++; out[o++] = 1; memset(out + o, 0, 4); o += 4; break;
        case 0x2F: // retransmit
            send_packet(last_resp, last_resp_len); return;
        case 0x30: { int sl = d[i++]; uint16_t v = (d[i] << 8) | d[i + 1]; i += 2; if (sl >= 1 && sl <= 2) coins[sl - 1] = coins[sl - 1] > v ? coins[sl - 1] - v : 0; out[o++] = 1; break; }
        case 0x35: { int sl = d[i++]; uint16_t v = (d[i] << 8) | d[i + 1]; i += 2; if (sl >= 1 && sl <= 2) coins[sl - 1] += v; out[o++] = 1; break; }
        case 0x31: case 0x36: i += 3; out[o++] = 1; break;
        case 0x32: { int nb = d[i++]; i += nb; out[o++] = 1; break; }
        case 0x33: case 0x34: i += 2; out[o++] = 1; break;
        case 0x37: i += 2; out[o++] = 1; break;
        case 0x38: { int nb = d[i++]; i += nb * 2; out[o++] = 1; break; }
        case 0x39: { int nb = d[i++]; i += nb; out[o++] = 1; break; }
        case 0x70: { // comandos Namco / sub-serial da placa (COM3)
            uint8_t sub = d[i++];
            // Sub-serial: respostas medidas no guest. Sem elas a escrita em
            // COM3 e engolida e os switches do Test Mode congelam.
            if (sub == 0x03) { out[o++] = 1; out[o++] = 0; }               // status -> 01 00
            else if (sub == 0x16) { if (i + 2 <= dn) i += 2; out[o++] = 1; } // abre -> 01
            else if (sub == 0x15) { if (i + 2 <= dn) i += 2; out[o++] = 1; out[o++] = 0; } // RX -> 01 00
            else if (sub == 0x05) { // TX: 70 05 <len> <bytes...> -> 01 01 00
                int len = i < dn ? d[i++] : 0;
                if (i + len > dn) len = dn - i;
                i += len; out[o++] = 1; out[o++] = 1; out[o++] = 0;
            }
            else if (sub == 0x18) { // 70 18 'P' 'L' modo ...
                i += 2;
                uint8_t m = d[i++];
                i += (m == 0x02) ? 2 : 1;
                out[o++] = 1; out[o++] = 0;
            }
            else { hexlog("JVS: 70 desconhecido:", d + i - 2, dn - i + 2); out[o++] = 1; out[o++] = 1; i = dn; }
            break;
        }
        case 0x74: {
            uint8_t sub = d[i++];
            if (sub == 0x11) { i++; out[o++] = 1; memset(out + o, 0, 4); o += 4; }
            else if (sub == 0x12) { i += 3; out[o++] = 1; }
            else { out[o++] = 1; i = dn; }
            break;
        }
        case 0x78: case 0x7D: case 0x7E: case 0x7F:
            out[o++] = 1; out[o++] = 1; i = dn; break;
        default:
            unknown = 1;
            hexlog("JVS: comando desconhecido, pacote:", d, dn);
            out[o++] = 1; // reporta OK e ignora o resto
            i = dn;
            break;
        }
    }
    if (verbose || unknown) { hexlog("JVS <-", d, dn); log_count++; }
    if (respond) {
        if (verbose) hexlog("JVS ->", out, o);
        send_packet(out, o);
    }
}

static void parse_rx(void) {
    // procura pacotes completos em rx
    for (;;) {
        int s = 0;
        while (s < rx_len && rx[s] != 0xE0) s++;
        if (s) { memmove(rx, rx + s, rx_len - s); rx_len -= s; }
        if (rx_len < 3) return;
        // desescapa a partir do byte 1
        uint8_t pk[600]; int pn = 0, i = 1, need = -1;
        while (i < rx_len) {
            uint8_t b = rx[i++];
            if (b == 0xE0) { // novo sync no meio: descarta o lixo anterior
                memmove(rx, rx + i - 1, rx_len - (i - 1)); rx_len -= i - 1; pn = -1; break;
            }
            if (b == 0xD0) { if (i >= rx_len) return; b = rx[i++] + 1; }
            pk[pn++] = b;
            if (pn == 2) need = 2 + pk[1];
            if (need > 0 && pn >= need) break;
        }
        if (pn < 0) continue;
        if (need < 0 || pn < need) return; // incompleto
        memmove(rx, rx + i, rx_len - i); rx_len -= i;
        uint8_t sum = 0; for (int k = 0; k < need - 1; k++) sum += pk[k];
        if (sum != pk[need - 1]) { hexlog("JVS: checksum invalido", pk, need); continue; }
        process(pk, need - 1);
    }
}

void jvs_write(const void *buf, DWORD n) {
    lock();
    // uma escrita nova descarta respostas antigas não lidas
    tx_len = tx_pos = 0;
    if (rx_len + (int)n > (int)sizeof rx) rx_len = 0;
    memcpy(rx + rx_len, buf, n); rx_len += n;
    parse_rx();
    unlock();
}

DWORD jvs_read(void *buf, DWORD n) {
    lock();
    DWORD avail = tx_len - tx_pos;
    if (n > avail) n = avail;
    memcpy(buf, tx + tx_pos, n); tx_pos += n;
    if (tx_pos >= tx_len) tx_len = tx_pos = 0;
    unlock();
    if (!n) Sleep(1);
    return n;
}
