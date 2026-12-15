// mkdxinput.exe: roda no mesmo prefixo Wine do jogo e imprime (JSON, uma linha por quadro)
// o estado dos controles XInput e dos joysticks/volantes winmm, do jeito que o jogo os enxerga.
// Usado pelo configurador de controles (mkdx-config).
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmsystem.h>
#include <stdio.h>

typedef struct { WORD wButtons; BYTE bLeftTrigger, bRightTrigger; SHORT sThumbLX, sThumbLY, sThumbRX, sThumbRY; } XGP;
typedef struct { DWORD dwPacketNumber; XGP Gamepad; } XST;

static void json_str(const char *s) {
    putchar('"');
    for (; *s; s++) {
        unsigned char c = *s;
        if (c == '"' || c == '\\') { putchar('\\'); putchar(c); }
        else if (c < 0x20 || c >= 0x7f) putchar('?');
        else putchar(c);
    }
    putchar('"');
}

static double norm(DWORD v, UINT lo, UINT hi) {
    if (hi <= lo) { lo = 0; hi = 65535; }
    double f = ((double)v - lo) / (double)(hi - lo) * 2.0 - 1.0;
    return f < -1 ? -1 : f > 1 ? 1 : f;
}

int main(void) {
    DWORD (WINAPI *xget)(DWORD, XST*) = NULL;
    const char *dlls[] = { "xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll" };
    for (int i = 0; i < 3 && !xget; i++) { HMODULE m = LoadLibraryA(dlls[i]); if (m) xget = (void*)GetProcAddress(m, "XInputGetState"); }
    JOYCAPSA caps[16]; int capok[16] = {0}; DWORD lastscan = 0;
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);
    for (;;) {
        DWORD now = GetTickCount();
        if (now - lastscan > 1500 || !lastscan) {
            lastscan = now;
            for (int i = 0; i < 16; i++) capok[i] = joyGetDevCapsA(i, &caps[i], sizeof caps[i]) == JOYERR_NOERROR;
        }
        printf("{\"pads\":[");
        int first = 1;
        for (DWORD u = 0; u < 4 && xget; u++) {
            XST x;
            if (xget(u, &x) != 0) continue;
            printf("%s{\"i\":%lu,\"b\":%u,\"lx\":%.3f,\"ly\":%.3f,\"rx\":%.3f,\"ry\":%.3f,\"lt\":%.3f,\"rt\":%.3f}",
                first ? "" : ",", u, x.Gamepad.wButtons,
                x.Gamepad.sThumbLX / 32767.0, x.Gamepad.sThumbLY / 32767.0, x.Gamepad.sThumbRX / 32767.0,
                x.Gamepad.sThumbRY / 32767.0, x.Gamepad.bLeftTrigger / 255.0, x.Gamepad.bRightTrigger / 255.0);
            first = 0;
        }
        printf("],\"joys\":[");
        first = 1;
        for (int i = 0; i < 16; i++) {
            if (!capok[i]) continue;
            JOYINFOEX st = { sizeof st, JOY_RETURNALL };
            if (joyGetPosEx(i, &st) != JOYERR_NOERROR) continue;
            JOYCAPSA *c = &caps[i];
            printf("%s{\"i\":%d,\"name\":", first ? "" : ",", i);
            json_str(c->szPname);
            printf(",\"na\":%u,\"nb\":%u,\"mid\":%u,\"pid\":%u,\"axes\":[%.3f,%.3f,%.3f,%.3f,%.3f,%.3f],\"b\":%lu,\"pov\":%ld}",
                c->wNumAxes, c->wNumButtons, c->wMid, c->wPid,
                norm(st.dwXpos, c->wXmin, c->wXmax), norm(st.dwYpos, c->wYmin, c->wYmax),
                norm(st.dwZpos, c->wZmin, c->wZmax), norm(st.dwRpos, c->wRmin, c->wRmax),
                norm(st.dwUpos, c->wUmin, c->wUmax), norm(st.dwVpos, c->wVmin, c->wVmax),
                st.dwButtons, st.dwPOV == JOY_POVCENTERED ? -1L : (long)st.dwPOV);
            first = 0;
        }
        printf("]}\n");
        fflush(stdout);
        Sleep(30);
    }
}
