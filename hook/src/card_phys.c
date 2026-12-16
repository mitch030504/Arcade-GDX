/*
 * card_phys.c - a PN53x/MIFARE reader behind the bngrw card surface.
 *
 * Ported from the main project's systemes3recomp/src/runtime/card_phys.c and
 * kept in the fork so the physical path is software above the reader
 * transport, not a hardware-only gap.  The wire format and the card record
 * are the measured model in systemes3recomp/docs/banapassport.md; the bngrw
 * generation table (8 x 0x88 bytes) is read from the user's original DLL at
 * runtime rather than copied into this source.
 *
 * Nothing here invents hardware: a poll either reads a card or returns
 * CARD_PHYS_NO_CARD.  The simulated PN53x is a transport selected by name
 * (sim[:image]) and constructed by tests; it is never silently substituted
 * for a real port.
 */

#if !defined(_WIN32) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif

#include "card_phys.h"
#include "card_block.h"

#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <fcntl.h>
#include <poll.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>
#endif

#include "card_phys_blowfish.inc"

#define NAMCO_KEY_A { 0x60, 0x90, 0xD0, 0x06, 0x32, 0xF5 }

/* bngrw.dll's generation table: eight 0x88-byte entries, name + 128-byte key. */
#define BNGRW_TABLE_STRIDE 0x88u
#define BNGRW_TABLE_NAME   8u

/* --------------------------------------------------------------- helpers - */

static void set_error(char *err, size_t cap, const char *fmt, ...)
{
    va_list ap;
    if (!err || !cap) return;
    va_start(ap, fmt);
    vsnprintf(err, cap, fmt, ap);
    va_end(ap);
}

static uint32_t rd32le(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void wr32le(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static uint64_t now_ms(void)
{
#ifdef _WIN32
    return (uint64_t)GetTickCount64();
#else
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)(ts.tv_nsec / 1000000);
#endif
}

static int ascii_ieq(const char *a, const char *b)
{
    if (!a || !b) return 0;
    while (*a && *b) {
        char ca = *a, cb = *b;
        if (ca >= 'A' && ca <= 'Z') ca = (char)(ca - 'A' + 'a');
        if (cb >= 'A' && cb <= 'Z') cb = (char)(cb - 'A' + 'a');
        if (ca != cb) return 0;
        a++; b++;
    }
    return *a == '\0' && *b == '\0';
}

int card_reader_mode_from_string(const char *value)
{
    if (value && ascii_ieq(value, "pn53x")) return CARD_READER_PN53X;
    return CARD_READER_VIRTUAL;
}

/* ------------------------------------------------------------- blowfish - */

static int bf_init_words(uint32_t *ctx, int words)
{
    size_t need = (size_t)words * 8u;
    const char *h = CARD_PHYS_BF_INIT_HEX;
    int i;

    if (strlen(h) < need) return -1;
    for (i = 0; i < words; i++) {
        uint32_t v = 0;
        int k;
        for (k = 0; k < 8; k++) {
            char c = h[(size_t)i * 8u + (size_t)k];
            unsigned d;
            if (c >= '0' && c <= '9') d = (unsigned)(c - '0');
            else if (c >= 'A' && c <= 'F') d = (unsigned)(c - 'A' + 10);
            else if (c >= 'a' && c <= 'f') d = (unsigned)(c - 'a' + 10);
            else return -1;
            v = (v << 4) | d;
        }
        ctx[i] = v;
    }
    return 0;
}

static uint32_t bf_f(const uint32_t *ctx, uint32_t x)
{
    return ((ctx[18 + (x >> 24)] +
             ctx[18 + 256 + ((x >> 16) & 0xFFu)]) ^
            ctx[18 + 512 + ((x >> 8) & 0xFFu)]) +
           ctx[18 + 768 + (x & 0xFFu)];
}

static void bf_encrypt_words(const uint32_t *ctx, uint32_t *xl, uint32_t *xr)
{
    uint32_t l = *xl, r = *xr;
    int i;
    for (i = 0; i < 16; i++) {
        uint32_t t;
        l ^= ctx[i];
        r ^= bf_f(ctx, l);
        t = l; l = r; r = t;
    }
    {
        uint32_t t = l; l = r; r = t;
    }
    r ^= ctx[16];
    l ^= ctx[17];
    *xl = l;
    *xr = r;
}

static void bf_decrypt_words(const uint32_t *ctx, uint32_t *xl, uint32_t *xr)
{
    uint32_t l = *xl, r = *xr;
    int i;
    for (i = 17; i >= 2; i--) {
        uint32_t t;
        l ^= ctx[i];
        r ^= bf_f(ctx, l);
        t = l; l = r; r = t;
    }
    {
        uint32_t t = l; l = r; r = t;
    }
    r ^= ctx[1];
    l ^= ctx[0];
    *xl = l;
    *xr = r;
}

void card_phys_blowfish_init(uint32_t ctx[CARD_PHYS_BF_WORDS],
                             const uint8_t *key, size_t key_len)
{
    size_t j = 0;
    int i;
    uint32_t l = 0, r = 0;

    if (!ctx || !key || key_len == 0) return;
    (void)bf_init_words(ctx, CARD_PHYS_BF_WORDS);

    for (i = 0; i < 18; i++) {
        uint32_t d = 0;
        int k;
        for (k = 0; k < 4; k++) {
            d = (d << 8) | key[j];
            j = (j + 1) % key_len;
        }
        ctx[i] ^= d;
    }
    for (i = 0; i < CARD_PHYS_BF_WORDS; i += 2) {
        bf_encrypt_words(ctx, &l, &r);
        ctx[i] = l;
        ctx[i + 1] = r;
    }
}

void card_phys_blowfish_encrypt(const uint32_t ctx[CARD_PHYS_BF_WORDS],
                                uint8_t block[8])
{
    uint32_t l = rd32le(block), r = rd32le(block + 4);
    bf_encrypt_words(ctx, &l, &r);
    wr32le(block, l);
    wr32le(block + 4, r);
}

void card_phys_blowfish_decrypt(const uint32_t ctx[CARD_PHYS_BF_WORDS],
                                uint8_t block[8])
{
    uint32_t l = rd32le(block), r = rd32le(block + 4);
    bf_decrypt_words(ctx, &l, &r);
    wr32le(block, l);
    wr32le(block + 4, r);
}

/* -------------------------------------------------------- bngrw key table - */

static int bngrw_table_offset(const uint8_t *data, size_t len,
                              size_t *table_off, char *err, size_t cap)
{
    size_t i;
    static const char name0[8] = { 'N', 'B', 'G', 'I', 'C', '0', 0, 0 };

    for (i = 0; i + 8 + 7 * BNGRW_TABLE_STRIDE <= len; i++) {
        int g;
        if (memcmp(data + i, name0, sizeof name0) != 0) continue;
        for (g = 0; g < 8; g++) {
            const uint8_t *e = data + i + (size_t)g * BNGRW_TABLE_STRIDE;
            if (memcmp(e, "NBGIC", 5) != 0 || e[6] != 0 || e[7] != 0)
                break;
            if (e[5] != (uint8_t)('0' + g)) break;
        }
        if (g == 8) {
            *table_off = i;
            return 0;
        }
    }
    set_error(err, cap, "no complete NBGIC0..NBGIC7 table at stride 0x88");
    return CARD_PHYS_ERR_KEYS;
}

int card_phys_load_keys(const char *dll_path,
                        uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES],
                        char *err, size_t cap)
{
    FILE *f;
    long size;
    uint8_t *data;
    size_t off = 0;
    int g, rc;

    if (!dll_path || !*dll_path) {
        set_error(err, cap, "no bngrw.dll path");
        return CARD_PHYS_ERR_ARG;
    }
    f = fopen(dll_path, "rb");
    if (!f) {
        set_error(err, cap, "cannot open %s: %s", dll_path, strerror(errno));
        return CARD_PHYS_ERR_IO;
    }
    if (fseek(f, 0, SEEK_END) != 0 || (size = ftell(f)) <= 0 ||
        fseek(f, 0, SEEK_SET) != 0 || size > 64 * 1024 * 1024) {
        fclose(f);
        set_error(err, cap, "%s: unreadable size", dll_path);
        return CARD_PHYS_ERR_IO;
    }
    data = (uint8_t *)malloc((size_t)size);
    if (!data) {
        fclose(f);
        set_error(err, cap, "%s: out of memory", dll_path);
        return CARD_PHYS_ERR_IO;
    }
    if (fread(data, 1, (size_t)size, f) != (size_t)size) {
        free(data);
        fclose(f);
        set_error(err, cap, "%s: short read", dll_path);
        return CARD_PHYS_ERR_IO;
    }
    fclose(f);

    rc = bngrw_table_offset(data, (size_t)size, &off, err, cap);
    if (rc == CARD_PHYS_OK) {
        for (g = 0; g < 8; g++) {
            const uint8_t *e = data + off + (size_t)g * BNGRW_TABLE_STRIDE;
            memcpy(keys[g], e + BNGRW_TABLE_NAME, CARD_PHYS_KEY_BYTES);
        }
    }
    free(data);
    return rc;
}

/* ------------------------------------------------------------- the record - */

int card_phys_decode_record(const uint8_t block1[CARD_PHYS_BLOCK_BYTES],
                            const uint8_t (*keys)[CARD_PHYS_KEY_BYTES],
                            CardPhysCard *card, char *err, size_t cap)
{
    uint32_t ctx[CARD_PHYS_BF_WORDS];
    uint8_t plain[8];
    uint8_t xor_byte;
    int gen, i;

    if (!block1 || !card) {
        set_error(err, cap, "no block or card");
        return CARD_PHYS_ERR_ARG;
    }
    if (block1[0] != 0x00 || block1[1] != 0x02) {
        set_error(err, cap, "block 1 version is %02X%02X, not 0002",
                  block1[0], block1[1]);
        return CARD_PHYS_ERR_RECORD;
    }
    if (memcmp(block1 + 2, "NBGIC", 5) != 0) {
        set_error(err, cap, "block 1[2..6] is not NBGIC");
        return CARD_PHYS_ERR_RECORD;
    }
    if (block1[7] < '0' || block1[7] > '7') {
        set_error(err, cap, "generation digit %02X is not 0..7", block1[7]);
        return CARD_PHYS_ERR_RECORD;
    }
    gen = block1[7] - '0';
    snprintf(card->record, sizeof card->record, "NBGIC%c", block1[7]);
    card->generation = gen;
    card->have_block1 = 1;

    if (!keys) {
        set_error(err, cap,
                  "card says %s but bngrw.dll's generation keys are not "
                  "available; set [Card] KeyDll", card->record);
        return CARD_PHYS_ERR_KEYS;
    }

    memcpy(plain, block1 + 8, sizeof plain);
    card_phys_blowfish_init(ctx, keys[gen], CARD_PHYS_KEY_BYTES);
    card_phys_blowfish_decrypt(ctx, plain);

    xor_byte = 0;
    for (i = 0; i < 7; i++) xor_byte ^= plain[i];
    if (xor_byte != plain[7]) {
        set_error(err, cap,
                  "%s record failed the XOR check (%02X != %02X); the key "
                  "material or the card is not this game's",
                  card->record, xor_byte, plain[7]);
        return CARD_PHYS_ERR_RECORD;
    }
    memcpy(card->identity, plain, 7);
    card->identity[7] = (uint8_t)gen;
    /* The retail game has three validators: 0/3/6/7, 2/5/6/7 and 1/4/6/7.
     * Only 6 and 7 satisfy all three. */
    card->identity_valid = (gen == 6 || gen == 7);
    if (!card->identity_valid) {
        set_error(err, cap,
                  "%s passes the signature but generation %d is rejected by "
                  "one of the game's validators", card->record, gen);
        return CARD_PHYS_ERR_RECORD;
    }
    return CARD_PHYS_OK;
}

/* ------------------------------------------------------------- the block - */

static int access_valid(const char *s)
{
    size_t n, i;
    if (!s) return 0;
    n = strlen(s);
    if (n < 1 || n > 20) return 0;
    for (i = 0; i < n; i++)
        if (s[i] < '0' || s[i] > '9') return 0;
    return 1;
}

static void u64_20digits(uint64_t v, char out[21])
{
    int i;
    out[20] = '\0';
    for (i = 19; i >= 0; i--) {
        out[i] = (char)('0' + (int)(v % 10u));
        v /= 10u;
    }
}

static void derive_access(const uint8_t block0[16], char out[21])
{
    uint64_t h = UINT64_C(1469598103934665603);
    int i;
    for (i = 0; i < 16; i++) {
        h ^= block0[i];
        h *= UINT64_C(1099511628211);
    }
    u64_20digits(h % UINT64_C(10000000000000000000), out);
}

int card_phys_build_block(const CardPhysCard *card, const char *access_override,
                          uint8_t out[CARD_PHYS_CARD_BYTES],
                          char *err, size_t cap)
{
    static const char hex[] = "0123456789ABCDEF";
    int i;

    if (!card || !out) {
        set_error(err, cap, "no card or output");
        return CARD_PHYS_ERR_ARG;
    }

    /* The same template the virtual card uses; the physical fields replace
     * the identity and the access code.  Keeping one template is what keeps a
     * physical tap and a virtual insert the same shape to the game. */
    card_block_default(out);

    memcpy(out + CARD_BLOCK_CHIP_OFF, card->block0, 16);
    for (i = 0; i < 16; i++) {
        out[CARD_BLOCK_CHIP_HEX_OFF + i * 2] =
            (uint8_t)hex[card->block0[i] >> 4];
        out[CARD_BLOCK_CHIP_HEX_OFF + i * 2 + 1] =
            (uint8_t)hex[card->block0[i] & 0x0F];
    }
    out[CARD_BLOCK_CHIP_HEX_OFF + 32] = '\0';

    memset(out + CARD_BLOCK_ACCESS_OFF, 0, 40);
    if (access_valid(access_override)) {
        memcpy(out + CARD_BLOCK_ACCESS_OFF, access_override,
               strlen(access_override));
    } else if (access_valid(card->access)) {
        memcpy(out + CARD_BLOCK_ACCESS_OFF, card->access, strlen(card->access));
    } else {
        char derived[21];
        derive_access(card->block0, derived);
        memcpy(out + CARD_BLOCK_ACCESS_OFF, derived, 20);
    }
    out[CARD_BLOCK_ACCESS_OFF + 39] = '\0';

    if (card->record[0])
        memcpy(out + CARD_BLOCK_RECORD_OFF, card->record, 6);
    return CARD_PHYS_OK;
}

/* --------------------------------------------------------------- protocol - */

#define PN53X_TIMEOUT_MS 120

static void phys_trace(const char *dir, const uint8_t *p, size_t n)
{
    static int on = -1;
    size_t i;
    if (on < 0) on = getenv("AGDX_TRACE_CARD_PHYS") != NULL;
    if (!on) return;
    fprintf(stderr, "[card-phys] %s", dir);
    for (i = 0; i < n && i < 32; i++) fprintf(stderr, " %02X", p[i]);
    if (n > 32) fprintf(stderr, " ...");
    fputc('\n', stderr);
}

static int pn53x_cmd(CardPhysLink *link, const uint8_t *cmd, size_t cmd_len,
                     uint8_t *resp, size_t resp_cap, int timeout_ms,
                     char *err, size_t cap)
{
    int rc;
    if (!link || !link->transceive)
        return CARD_PHYS_ERR_ARG;
    phys_trace("->", cmd, cmd_len);
    rc = link->transceive(link->ctx, cmd, cmd_len, resp, resp_cap, timeout_ms,
                          err, cap);
    if (rc < 0) return rc;
    phys_trace("<-", resp, (size_t)rc);
    if (rc < 2 || resp[0] != 0xD5) {
        set_error(err, cap, "response is not a PN53x reply (first byte %02X)",
                  rc ? resp[0] : 0);
        return CARD_PHYS_ERR_PROTO;
    }
    return rc;
}

static int pn53x_in_list(CardPhysLink *link, uint8_t *uid, unsigned *uid_len,
                         int *sak, char *err, size_t cap)
{
    uint8_t cmd[] = { 0xD4, 0x4A, 0x01, 0x00 };
    uint8_t resp[32];
    int rc = pn53x_cmd(link, cmd, sizeof cmd, resp, sizeof resp,
                       PN53X_TIMEOUT_MS, err, cap);
    if (rc < 0) return rc;
    if (resp[1] != 0x4B || rc < 3) {
        set_error(err, cap, "InListPassiveTarget reply is malformed");
        return CARD_PHYS_ERR_PROTO;
    }
    if (resp[2] == 0) return CARD_PHYS_NO_CARD;
    if (resp[2] != 1) {
        set_error(err, cap, "%u targets in the field; a cabinet reader has one",
                  resp[2]);
        return CARD_PHYS_ERR_CARD;
    }
    /* D5 4B NbTg Tg SENS_RES(2) SEL_RES NFCIDLen NFCID */
    if (rc < 8) {
        set_error(err, cap, "InListPassiveTarget target record is short");
        return CARD_PHYS_ERR_PROTO;
    }
    *sak = resp[6];
    *uid_len = resp[7];
    if (*uid_len == 0 || *uid_len > CARD_PHYS_UID_MAX || rc < 8 + (int)*uid_len) {
        set_error(err, cap, "InListPassiveTarget UID length %u is invalid",
                  *uid_len);
        return CARD_PHYS_ERR_PROTO;
    }
    memcpy(uid, resp + 8, *uid_len);
    return CARD_PHYS_OK;
}

static int pn53x_auth(CardPhysLink *link, unsigned block,
                      const uint8_t *uid, unsigned uid_len,
                      char *err, size_t cap)
{
    static const uint8_t key_a[6] = NAMCO_KEY_A;
    uint8_t cmd[5 + 6 + CARD_PHYS_UID_MAX];
    uint8_t resp[16];
    size_t n = 0;
    int rc;

    if (uid_len < 4 || uid_len > CARD_PHYS_UID_MAX) {
        set_error(err, cap, "cannot authenticate with a %u-byte UID", uid_len);
        return CARD_PHYS_ERR_CARD;
    }
    cmd[n++] = 0xD4; cmd[n++] = 0x40; cmd[n++] = 0x01;
    cmd[n++] = 0x60;                       /* authenticate with key A */
    cmd[n++] = (uint8_t)block;
    memcpy(cmd + n, key_a, sizeof key_a); n += sizeof key_a;
    memcpy(cmd + n, uid, uid_len); n += uid_len;

    rc = pn53x_cmd(link, cmd, n, resp, sizeof resp, PN53X_TIMEOUT_MS, err, cap);
    if (rc < 0) return rc;
    if (resp[1] != 0x41 || rc < 3) {
        set_error(err, cap, "authenticate reply is malformed");
        return CARD_PHYS_ERR_PROTO;
    }
    if (resp[2] != 0x00) {
        set_error(err, cap,
                  "MIFARE authentication failed (status %02X); the card is "
                  "not using the Namco key or is not a MIFARE Classic",
                  resp[2]);
        return CARD_PHYS_ERR_CARD;
    }
    return CARD_PHYS_OK;
}

static int pn53x_read_block(CardPhysLink *link, unsigned block,
                            uint8_t out[CARD_PHYS_BLOCK_BYTES],
                            char *err, size_t cap)
{
    uint8_t cmd[] = { 0xD4, 0x40, 0x01, 0x30, 0x00 };
    uint8_t resp[32];
    int rc;

    cmd[4] = (uint8_t)block;
    rc = pn53x_cmd(link, cmd, sizeof cmd, resp, sizeof resp, PN53X_TIMEOUT_MS,
                   err, cap);
    if (rc < 0) return rc;
    if (resp[1] != 0x41 || rc < 3) {
        set_error(err, cap, "read reply is malformed");
        return CARD_PHYS_ERR_PROTO;
    }
    if (resp[2] != 0x00) {
        set_error(err, cap, "MIFARE read of block %u failed (status %02X)",
                  block, resp[2]);
        return CARD_PHYS_ERR_CARD;
    }
    if (rc < 3 + CARD_PHYS_BLOCK_BYTES) {
        set_error(err, cap, "read of block %u returned %d bytes", block,
                  rc - 3);
        return CARD_PHYS_ERR_PROTO;
    }
    memcpy(out, resp + 3, CARD_PHYS_BLOCK_BYTES);
    return CARD_PHYS_OK;
}

static int pn53x_write_block(CardPhysLink *link, unsigned block,
                             const uint8_t data[CARD_PHYS_BLOCK_BYTES],
                             char *err, size_t cap)
{
    uint8_t cmd[5 + CARD_PHYS_BLOCK_BYTES];
    uint8_t resp[16];
    int rc;

    cmd[0] = 0xD4; cmd[1] = 0x40; cmd[2] = 0x01;
    cmd[3] = 0xA0; cmd[4] = (uint8_t)block;
    memcpy(cmd + 5, data, CARD_PHYS_BLOCK_BYTES);

    rc = pn53x_cmd(link, cmd, sizeof cmd, resp, sizeof resp, PN53X_TIMEOUT_MS,
                   err, cap);
    if (rc < 0) return rc;
    if (resp[1] != 0x41 || rc < 3) {
        set_error(err, cap, "write reply is malformed");
        return CARD_PHYS_ERR_PROTO;
    }
    if (resp[2] != 0x00) {
        set_error(err, cap, "MIFARE write of block %u failed (status %02X)",
                  block, resp[2]);
        return CARD_PHYS_ERR_CARD;
    }
    return CARD_PHYS_OK;
}

static void pn53x_release(CardPhysLink *link)
{
    uint8_t cmd[] = { 0xD4, 0x52, 0x01 };
    uint8_t resp[8];
    char ignore[64];
    (void)pn53x_cmd(link, cmd, sizeof cmd, resp, sizeof resp, 50, ignore,
                    sizeof ignore);
}

int card_phys_read(CardPhysLink *link,
                   const uint8_t (*keys)[CARD_PHYS_KEY_BYTES],
                   CardPhysCard *card, int timeout_ms, char *err, size_t cap)
{
    int rc, sak = 0;

    (void)timeout_ms;
    if (!link || !card) {
        set_error(err, cap, "no link or card");
        return CARD_PHYS_ERR_ARG;
    }
    memset(card, 0, sizeof *card);
    card->generation = -1;

    rc = pn53x_in_list(link, card->uid, &card->uid_len, &sak, err, cap);
    if (rc != CARD_PHYS_OK) return rc;

    if (sak != 0x08) {
        set_error(err, cap,
                  "card SAK is %02X, not 08 (MIFARE Classic 1K); this reader "
                  "path handles the card the cabinet uses", sak);
        pn53x_release(link);
        return CARD_PHYS_ERR_CARD;
    }

    rc = pn53x_auth(link, 0, card->uid, card->uid_len, err, cap);
    if (rc != CARD_PHYS_OK) { pn53x_release(link); return rc; }

    rc = pn53x_read_block(link, 0, card->block0, err, cap);
    if (rc != CARD_PHYS_OK) { pn53x_release(link); return rc; }

    rc = pn53x_read_block(link, 1, card->block1, err, cap);
    if (rc != CARD_PHYS_OK) { pn53x_release(link); return rc; }
    card->have_block1 = 1;

    pn53x_release(link);

    /* A signature-valid record is the cabinet's card.  A record that is not
     * this game's is refused here rather than presented as a usable identity;
     * block 0 alone still identifies the physical card, so keep it. */
    if (keys) {
        char record_err[CARD_PHYS_ERROR_MAX];
        int drc = card_phys_decode_record(card->block1, keys, card, record_err,
                                          sizeof record_err);
        if (drc != CARD_PHYS_OK) {
            set_error(err, cap, "%s", record_err);
            return drc;
        }
    } else {
        /* No DLL to check the cipher, but the signature is in the clear and
         * still says whether this is a Banapassport record at all. */
        if (card->block1[0] != 0x00 || card->block1[1] != 0x02 ||
            memcmp(card->block1 + 2, "NBGIC", 5) != 0 ||
            card->block1[7] < '0' || card->block1[7] > '7') {
            set_error(err, cap,
                      "block 1 is not an NBGIC record (version %02X%02X)",
                      card->block1[0], card->block1[1]);
            return CARD_PHYS_ERR_RECORD;
        }
        snprintf(card->record, sizeof card->record, "NBGIC%c",
                 card->block1[7]);
        card->generation = card->block1[7] - '0';
    }
    return CARD_PHYS_OK;
}

int card_phys_write(CardPhysLink *link, const CardPhysCard *card, unsigned block,
                    const uint8_t data[CARD_PHYS_BLOCK_BYTES],
                    char *err, size_t cap)
{
    int rc;

    if (!link || !card || !data) {
        set_error(err, cap, "no link, card or data");
        return CARD_PHYS_ERR_ARG;
    }
    if (block >= CARD_PHYS_BLOCKS) {
        set_error(err, cap, "block %u is outside a MIFARE Classic 1K",
                  block);
        return CARD_PHYS_ERR_ARG;
    }
    rc = pn53x_auth(link, block, card->uid, card->uid_len, err, cap);
    if (rc != CARD_PHYS_OK) { pn53x_release(link); return rc; }
    rc = pn53x_write_block(link, block, data, err, cap);
    pn53x_release(link);
    return rc;
}

/* ---------------------------------------------------------- simulated PN53x - */

struct CardPhysSim {
    uint8_t  image[CARD_PHYS_MIFARE_BYTES];
    uint8_t  uid[CARD_PHYS_UID_MAX];
    unsigned uid_len;
    int      sak;
    int      present;
    int      authed_sector;
    int      fault;
    char     path[512];
    int      file_backed;
    int      dirty;
    int      reads;
    int      writes;
};

static uint8_t *sim_block(CardPhysSim *s, unsigned block)
{
    return s->image + (size_t)block * CARD_PHYS_BLOCK_BYTES;
}

static void sim_blank(CardPhysSim *s)
{
    static const uint8_t key_a[6] = NAMCO_KEY_A;
    /* The record the fork's virtual card has always handed over: a generation
     * 6 signature.  It is not minted here (the game's key is not in this
     * source); it is the working template, and a real card carries its own. */
    static const uint8_t record[16] = {
        0x00, 0x02, 'N', 'B', 'G', 'I', 'C', '6',
        0xFA, 0xE9, 0x69, 0x00, 0xF6, 0x03, 0x00, 0x00
    };
    unsigned sec;

    memset(s->image, 0, sizeof s->image);
    /* Manufacturer block: a UID, its BCC, SAK 08 (MIFARE Classic 1K), ATQA. */
    s->image[0] = 0x3E; s->image[1] = 0x86; s->image[2] = 0xD0; s->image[3] = 0x2D;
    s->image[4] = (uint8_t)(s->image[0] ^ s->image[1] ^ s->image[2] ^ s->image[3]);
    s->image[5] = 0x08;
    s->image[6] = 0x04; s->image[7] = 0x00;
    memcpy(s->image + CARD_PHYS_BLOCK_BYTES, record, sizeof record);
    /* Every sector trailer: the Namco key A, transport access bits, key B FF. */
    for (sec = 0; sec < CARD_PHYS_SECTORS; sec++) {
        uint8_t *t = s->image + (sec * 4u + 3u) * CARD_PHYS_BLOCK_BYTES;
        memcpy(t, key_a, sizeof key_a);
        t[6] = 0xFF; t[7] = 0x07; t[8] = 0x80; t[9] = 0x69;
        memset(t + 10, 0xFF, 6);
    }
}

static int sim_save_path(CardPhysSim *s, char *err, size_t cap)
{
    FILE *f;
    if (!s->file_backed || !s->path[0]) {
        set_error(err, cap, "sim: no image path to save");
        return CARD_PHYS_ERR_ARG;
    }
    f = fopen(s->path, "wb");
    if (!f) {
        set_error(err, cap, "sim: cannot write %s: %s", s->path, strerror(errno));
        return CARD_PHYS_ERR_IO;
    }
    if (fwrite(s->image, 1, sizeof s->image, f) != sizeof s->image) {
        fclose(f);
        set_error(err, cap, "sim: short write to %s", s->path);
        return CARD_PHYS_ERR_IO;
    }
    if (fclose(f) != 0) {
        set_error(err, cap, "sim: cannot close %s: %s", s->path, strerror(errno));
        return CARD_PHYS_ERR_IO;
    }
    s->dirty = 0;
    return CARD_PHYS_OK;
}

static CardPhysSim *sim_alloc(void)
{
    CardPhysSim *s = (CardPhysSim *)calloc(1, sizeof *s);
    if (!s) return NULL;
    s->sak = 0x08;
    s->present = 1;
    s->authed_sector = -1;
    s->fault = CARD_PHYS_SIM_OK;
    return s;
}

CardPhysSim *card_phys_sim_create(const uint8_t image[CARD_PHYS_MIFARE_BYTES],
                                  int present)
{
    CardPhysSim *s = sim_alloc();
    if (!s) return NULL;
    if (image) memcpy(s->image, image, sizeof s->image);
    else sim_blank(s);
    s->present = present ? 1 : 0;
    memcpy(s->uid, s->image, 4);
    s->uid_len = 4;
    return s;
}

CardPhysSim *card_phys_sim_create_file(const char *path, char *err, size_t cap)
{
    CardPhysSim *s;
    FILE *f;
    size_t n;

    if (!path || !*path) {
        set_error(err, cap, "sim: empty image path");
        return NULL;
    }
    s = sim_alloc();
    if (!s) {
        set_error(err, cap, "sim: out of memory");
        return NULL;
    }
    snprintf(s->path, sizeof s->path, "%s", path);
    s->file_backed = 1;
    f = fopen(path, "rb");
    if (!f) {
        sim_blank(s);
        if (sim_save_path(s, err, cap) != CARD_PHYS_OK) {
            free(s);
            return NULL;
        }
    } else {
        n = fread(s->image, 1, sizeof s->image, f);
        fclose(f);
        if (n != sizeof s->image) {
            set_error(err, cap,
                      "sim: %s is %u bytes, not a 1024-byte MIFARE Classic 1K "
                      "image", path, (unsigned)n);
            free(s);
            return NULL;
        }
    }
    memcpy(s->uid, s->image, 4);
    s->uid_len = 4;
    s->sak = s->image[5] ? s->image[5] : 0x08;
    return s;
}

void card_phys_sim_destroy(CardPhysSim *s)
{
    free(s);
}

void card_phys_sim_set_present(CardPhysSim *s, int present)
{
    if (!s) return;
    s->present = present ? 1 : 0;
    s->authed_sector = -1;
}

void card_phys_sim_set_fault(CardPhysSim *s, int fault)
{
    if (s) s->fault = fault;
}

void card_phys_sim_set_sak(CardPhysSim *s, int sak)
{
    if (s) s->sak = sak;
}

int card_phys_sim_image(const CardPhysSim *s, uint8_t out[CARD_PHYS_MIFARE_BYTES])
{
    if (!s || !out) return CARD_PHYS_ERR_ARG;
    memcpy(out, s->image, sizeof s->image);
    return CARD_PHYS_OK;
}

int card_phys_sim_save(CardPhysSim *s, char *err, size_t cap)
{
    if (!s) {
        set_error(err, cap, "sim: no reader");
        return CARD_PHYS_ERR_ARG;
    }
    return sim_save_path(s, err, cap);
}

int card_phys_sim_reads(const CardPhysSim *s)
{
    return s ? s->reads : 0;
}

int card_phys_sim_writes(const CardPhysSim *s)
{
    return s ? s->writes : 0;
}

static int sim_transceive(void *ctx, const uint8_t *cmd, size_t cmd_len,
                          uint8_t *resp, size_t cap, int timeout_ms,
                          char *err, size_t ecap)
{
    CardPhysSim *s = (CardPhysSim *)ctx;
    unsigned block;

    (void)timeout_ms;
    if (!s || !cmd || !resp || cap < 3 || cmd_len < 2) {
        set_error(err, ecap, "sim: bad arguments");
        return CARD_PHYS_ERR_ARG;
    }
    if (s->fault == CARD_PHYS_SIM_NO_RESPONSE) {
        set_error(err, ecap, "sim: the reader did not answer (timeout)");
        return CARD_PHYS_ERR_IO;
    }
    if (s->fault == CARD_PHYS_SIM_BAD_PREFIX) {
        resp[0] = 0x00; resp[1] = 0x00;
        return 2;
    }
    if (cmd[0] != 0xD4) {
        set_error(err, ecap, "sim: command does not start D4");
        return CARD_PHYS_ERR_PROTO;
    }
    if (s->fault == CARD_PHYS_SIM_SHORT) {
        resp[0] = 0xD5; resp[1] = (uint8_t)(cmd[1] + 1);
        return 2;
    }

    switch (cmd[1]) {
    case 0x02:                                  /* GetFirmwareVersion */
        resp[0] = 0xD5; resp[1] = 0x03;
        resp[2] = 0x32; resp[3] = 0x01; resp[4] = 0x06; resp[5] = 0x07;
        return 6;
    case 0x14:                                  /* SAMConfiguration */
        resp[0] = 0xD5; resp[1] = 0x15; resp[2] = 0x00;
        return 3;
    case 0x4A:                                  /* InListPassiveTarget */
        resp[0] = 0xD5; resp[1] = 0x4B;
        if (!s->present) { resp[2] = 0x00; return 3; }
        resp[2] = 0x01; resp[3] = 0x01;
        resp[4] = 0x00; resp[5] = 0x04; resp[6] = (uint8_t)s->sak;
        resp[7] = (uint8_t)s->uid_len;
        memcpy(resp + 8, s->uid, s->uid_len);
        s->authed_sector = -1;
        return 8 + (int)s->uid_len;
    case 0x40: {                                /* InDataExchange */
        uint8_t mifare;
        if (cmd_len < 5) {
            set_error(err, ecap, "sim: short InDataExchange");
            return CARD_PHYS_ERR_PROTO;
        }
        mifare = cmd[3];
        block = cmd[4];
        resp[0] = 0xD5; resp[1] = 0x41;
        if (!s->present) { resp[2] = 0x01; return 3; }
        if (mifare == 0x60 || mifare == 0x61) {   /* authenticate key A/B */
            unsigned sector = block / 4u;
            const uint8_t *trailer, *want;
            if (sector >= CARD_PHYS_SECTORS || cmd_len < 5 + 6) {
                resp[2] = 0x14;
                return 3;
            }
            if (s->fault == CARD_PHYS_SIM_AUTH_FAIL) {
                resp[2] = 0x14;
                return 3;
            }
            if (cmd_len >= 11 + s->uid_len &&
                memcmp(cmd + 11, s->uid, s->uid_len) != 0) {
                resp[2] = 0x14;
                return 3;
            }
            trailer = sim_block(s, sector * 4u + 3u);
            want = (mifare == 0x61) ? trailer + 10 : trailer;
            if (memcmp(cmd + 5, want, 6) != 0) { resp[2] = 0x14; return 3; }
            s->authed_sector = (int)sector;
            resp[2] = 0x00;
            return 3;
        }
        if (mifare == 0x30) {                     /* read one block */
            if (block >= CARD_PHYS_BLOCKS ||
                s->authed_sector != (int)(block / 4u) ||
                s->fault == CARD_PHYS_SIM_READ_FAIL) {
                resp[2] = 0x14;
                return 3;
            }
            resp[2] = 0x00;
            memcpy(resp + 3, sim_block(s, block), CARD_PHYS_BLOCK_BYTES);
            s->reads++;
            return 3 + CARD_PHYS_BLOCK_BYTES;
        }
        if (mifare == 0xA0) {                     /* write one block */
            if (block >= CARD_PHYS_BLOCKS ||
                cmd_len < 5 + CARD_PHYS_BLOCK_BYTES ||
                s->authed_sector != (int)(block / 4u) ||
                block == 0 ||
                s->fault == CARD_PHYS_SIM_WRITE_FAIL) {
                resp[2] = 0x14;
                return 3;
            }
            memcpy(sim_block(s, block), cmd + 5, CARD_PHYS_BLOCK_BYTES);
            s->dirty = 1;
            s->writes++;
            if (s->file_backed) {
                char ignore[CARD_PHYS_ERROR_MAX];
                ignore[0] = '\0';
                (void)sim_save_path(s, ignore, sizeof ignore);
            }
            resp[2] = 0x00;
            return 3;
        }
        resp[2] = 0x14;
        return 3;
    }
    case 0x52:                                  /* InRelease */
        resp[0] = 0xD5; resp[1] = 0x53; resp[2] = 0x01; resp[3] = 0x00;
        s->authed_sector = -1;
        return 4;
    default:
        resp[0] = 0xD5; resp[1] = (uint8_t)(cmd[1] + 1); resp[2] = 0x00;
        return 3;
    }
}

CardPhysLink card_phys_sim_link(CardPhysSim *s)
{
    CardPhysLink link;
    link.ctx = s;
    link.transceive = sim_transceive;
    link.close = NULL;
    return link;
}

/* -------------------------------------------------------------- serial --- */

#ifdef _WIN32
typedef HANDLE SerialFd;
#define SERIAL_INVALID INVALID_HANDLE_VALUE
#else
typedef int SerialFd;
#define SERIAL_INVALID (-1)
#endif

typedef struct {
    SerialFd fd;
} SerialCtx;

#ifdef _WIN32
static int serial_write_all(SerialFd fd, const uint8_t *p, size_t n)
{
    size_t off = 0;
    while (off < n) {
        DWORD wrote = 0;
        DWORD chunk = (DWORD)((n - off) > 4096 ? 4096 : (n - off));
        if (!WriteFile(fd, p + off, chunk, &wrote, NULL) || wrote == 0)
            return -1;
        off += (size_t)wrote;
    }
    return 0;
}

static int serial_read_byte(SerialFd fd, uint8_t *b, uint64_t deadline)
{
    for (;;) {
        DWORD got = 0;
        if (ReadFile(fd, b, 1, &got, NULL) && got == 1) return 1;
        if (now_ms() >= deadline) return 0;
        Sleep(1);
    }
}
#else
static int serial_write_all(SerialFd fd, const uint8_t *p, size_t n)
{
    size_t off = 0;
    while (off < n) {
        ssize_t w = write(fd, p + off, n - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (w == 0) return -1;
        off += (size_t)w;
    }
    return 0;
}

static int serial_read_byte(SerialFd fd, uint8_t *b, uint64_t deadline)
{
    for (;;) {
        struct pollfd pfd;
        uint64_t now = now_ms();
        int wait;
        if (now >= deadline) return 0;
        wait = (int)(deadline - now);
        pfd.fd = fd;
        pfd.events = POLLIN;
        pfd.revents = 0;
        {
            int rc = poll(&pfd, 1, wait);
            if (rc < 0) {
                if (errno == EINTR) continue;
                return -1;
            }
            if (rc == 0) return 0;
        }
        if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) return -1;
        {
            ssize_t r = read(fd, b, 1);
            if (r == 1) return 1;
            if (r < 0 && errno != EINTR && errno != EAGAIN) return -1;
        }
    }
}
#endif

/*
 * Read one frame.  Returns 1 for an information frame, 0 for ACK, -1 for
 * NACK/timeout/IO.  The caller keeps its deadline across the ACK and the
 * response so one bad write cannot stall a frame.
 */
static int serial_read_frame(SerialFd fd, uint8_t *body, size_t cap,
                             size_t *body_len, uint64_t deadline,
                             char *err, size_t ecap)
{
    uint8_t b;
    uint8_t header[5];
    uint8_t len, lcs, dcs;
    size_t i, total;

    for (;;) {
        /* Resynchronise on 00 00 FF. */
        if (!serial_read_byte(fd, &header[0], deadline)) {
            set_error(err, ecap, "timed out waiting for a PN53x frame");
            return -1;
        }
        if (header[0] != 0x00) continue;
        if (!serial_read_byte(fd, &header[1], deadline)) return -1;
        if (header[1] != 0x00) continue;
        if (!serial_read_byte(fd, &header[2], deadline)) return -1;
        if (header[2] != 0xFF) continue;
        if (!serial_read_byte(fd, &len, deadline)) return -1;
        if (!serial_read_byte(fd, &lcs, deadline)) return -1;

        if (len == 0x00 && lcs == 0xFF) {
            /* ACK: one postamble byte. */
            if (!serial_read_byte(fd, &b, deadline)) return -1;
            return 0;
        }
        if (len == 0xFF && lcs == 0x00) {
            set_error(err, ecap, "the reader sent NACK");
            return -1;
        }
        if (len == 0xFF) {
            set_error(err, ecap, "extended PN53x frames are not supported");
            return -1;
        }
        if (((unsigned)len + lcs) & 0xFFu) {
            set_error(err, ecap, "PN53x length checksum is wrong");
            return -1;
        }
        if (len > cap) {
            set_error(err, ecap, "PN53x frame is %u bytes, buffer is %u",
                      len, (unsigned)cap);
            return -1;
        }
        total = len;
        for (i = 0; i < total; i++)
            if (!serial_read_byte(fd, body + i, deadline)) return -1;
        if (!serial_read_byte(fd, &dcs, deadline)) return -1;
        {
            uint8_t sum = 0;
            for (i = 0; i < total; i++) sum = (uint8_t)(sum + body[i]);
            if ((uint8_t)(sum + dcs) != 0) {
                set_error(err, ecap, "PN53x data checksum is wrong");
                return -1;
            }
        }
        if (!serial_read_byte(fd, &b, deadline)) return -1;   /* postamble */
        if (b != 0x00) {
            set_error(err, ecap, "PN53x frame has no postamble");
            return -1;
        }
        *body_len = total;
        return 1;
    }
}

static int serial_send_frame(SerialFd fd, const uint8_t *body, size_t n)
{
    uint8_t frame[300];
    size_t i;
    uint8_t sum = 0;
    if (n + 7 > sizeof frame) return -1;
    frame[0] = 0x00; frame[1] = 0x00; frame[2] = 0xFF;
    frame[3] = (uint8_t)n;
    frame[4] = (uint8_t)(0x100 - n);
    for (i = 0; i < n; i++) {
        frame[5 + i] = body[i];
        sum = (uint8_t)(sum + body[i]);
    }
    frame[5 + n] = (uint8_t)(0x100 - sum);
    frame[6 + n] = 0x00;
    return serial_write_all(fd, frame, n + 7);
}

static int serial_transceive(void *ctx, const uint8_t *cmd, size_t cmd_len,
                             uint8_t *resp, size_t resp_cap, int timeout_ms,
                             char *err, size_t ecap)
{
    SerialCtx *s = (SerialCtx *)ctx;
    uint64_t deadline;
    size_t body_len = 0;
    int rc;

    if (!s || s->fd == SERIAL_INVALID || !cmd || cmd_len == 0 || cmd_len > 260) {
        set_error(err, ecap, "serial: bad arguments");
        return CARD_PHYS_ERR_ARG;
    }
    if (timeout_ms <= 0) timeout_ms = PN53X_TIMEOUT_MS;

    if (serial_send_frame(s->fd, cmd, cmd_len) != 0) {
        set_error(err, ecap, "serial: write failed: %s", strerror(errno));
        return CARD_PHYS_ERR_IO;
    }
    deadline = now_ms() + (uint64_t)timeout_ms;
    rc = serial_read_frame(s->fd, resp, resp_cap, &body_len, deadline, err, ecap);
    if (rc < 0) return CARD_PHYS_ERR_PROTO;
    if (rc == 0) {
        /* ACK, then the response.  Some clones send the answer immediately
         * followed by the ACK; keep reading until a frame arrives. */
        rc = serial_read_frame(s->fd, resp, resp_cap, &body_len, deadline, err,
                               ecap);
        if (rc <= 0) {
            if (rc == 0) set_error(err, ecap, "only an ACK arrived");
            return CARD_PHYS_ERR_PROTO;
        }
    }
    return (int)body_len;
}

static void serial_close(void *ctx)
{
    SerialCtx *s = (SerialCtx *)ctx;
    if (!s) return;
#ifdef _WIN32
    if (s->fd != SERIAL_INVALID) CloseHandle(s->fd);
#else
    if (s->fd >= 0) close(s->fd);
#endif
    free(s);
}

/* Wake a PN532 in power-down and put it in normal SAM mode.  A reader that is
 * already awake ignores the wake bytes; a clone that does not answer the SAM
 * configuration is not fatal, the next command says whether it is there. */
static void serial_start(CardPhysLink *link)
{
    uint8_t wake[16];
    uint8_t sam[] = { 0xD4, 0x14, 0x01, 0x14, 0x01 };
    uint8_t r[16];
    char ignore[64];

    memset(wake, 0x00, sizeof wake);
    wake[0] = wake[1] = 0x55;
    (void)serial_write_all(((SerialCtx *)link->ctx)->fd, wake, sizeof wake);
#ifdef _WIN32
    Sleep(10);
#else
    usleep(10000);
#endif
    ignore[0] = '\0';
    (void)link->transceive(link->ctx, sam, sizeof sam, r, sizeof r, 200,
                           ignore, sizeof ignore);
}

#ifdef _WIN32
static int serial_open(const char *path, CardPhysLink *link,
                       char *err, size_t ecap)
{
    SerialCtx *s;
    HANDLE h;
    DCB dcb;
    COMMTIMEOUTS ct;
    char dev[300];

    if (!path || !*path) {
        set_error(err, ecap, "no COM port");
        return CARD_PHYS_ERR_ARG;
    }
    if (strncmp(path, "tty:", 4) == 0) path += 4;
    /* \\.\COM10 style names work for every port number. */
    if (path[0] == '\\' || strchr(path, '/'))
        snprintf(dev, sizeof dev, "%s", path);
    else
        snprintf(dev, sizeof dev, "\\\\.\\%s", path);

    h = CreateFileA(dev, GENERIC_READ | GENERIC_WRITE, 0, NULL,
                    OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) {
        set_error(err, ecap, "cannot open %s (error %lu)", dev,
                  (unsigned long)GetLastError());
        return CARD_PHYS_ERR_IO;
    }
    memset(&dcb, 0, sizeof dcb);
    dcb.DCBlength = sizeof dcb;
    if (!GetCommState(h, &dcb)) {
        set_error(err, ecap, "%s is not a serial port", dev);
        CloseHandle(h);
        return CARD_PHYS_ERR_IO;
    }
    dcb.BaudRate = CBR_115200;
    dcb.ByteSize = 8;
    dcb.Parity = NOPARITY;
    dcb.StopBits = ONESTOPBIT;
    dcb.fBinary = TRUE;
    dcb.fParity = FALSE;
    dcb.fOutxCtsFlow = FALSE;
    dcb.fOutxDsrFlow = FALSE;
    dcb.fDtrControl = DTR_CONTROL_ENABLE;
    dcb.fDsrSensitivity = FALSE;
    dcb.fRtsControl = RTS_CONTROL_ENABLE;
    dcb.fOutX = FALSE;
    dcb.fInX = FALSE;
    if (!SetCommState(h, &dcb)) {
        set_error(err, ecap, "%s: cannot set 115200 8N1 (error %lu)", dev,
                  (unsigned long)GetLastError());
        CloseHandle(h);
        return CARD_PHYS_ERR_IO;
    }
    (void)SetupComm(h, 4096, 4096);
    (void)PurgeComm(h, PURGE_RXCLEAR | PURGE_TXCLEAR);
    memset(&ct, 0, sizeof ct);
    ct.ReadIntervalTimeout = MAXDWORD;   /* return at once with what is there */
    ct.ReadTotalTimeoutMultiplier = 0;
    ct.ReadTotalTimeoutConstant = 0;
    ct.WriteTotalTimeoutMultiplier = 0;
    ct.WriteTotalTimeoutConstant = 1000;
    (void)SetCommTimeouts(h, &ct);

    s = (SerialCtx *)calloc(1, sizeof *s);
    if (!s) {
        CloseHandle(h);
        set_error(err, ecap, "out of memory");
        return CARD_PHYS_ERR_IO;
    }
    s->fd = h;
    link->ctx = s;
    link->transceive = serial_transceive;
    link->close = serial_close;
    serial_start(link);
    return CARD_PHYS_OK;
}
#else
static int serial_open(const char *path, CardPhysLink *link,
                       char *err, size_t ecap)
{
    SerialCtx *s;
    struct termios tio;
    int fd;

    fd = open(path, O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) {
        set_error(err, ecap, "cannot open %s: %s", path, strerror(errno));
        return CARD_PHYS_ERR_IO;
    }
    if (tcgetattr(fd, &tio) != 0) {
        set_error(err, ecap, "%s is not a serial port: %s", path,
                  strerror(errno));
        close(fd);
        return CARD_PHYS_ERR_IO;
    }
    cfmakeraw(&tio);
    tio.c_cflag |= (CLOCAL | CREAD);
    tio.c_cflag &= ~(PARENB | CSTOPB | CSIZE | CRTSCTS);
    tio.c_cflag |= CS8;
    cfsetispeed(&tio, B115200);
    cfsetospeed(&tio, B115200);
    tio.c_cc[VMIN] = 0;
    tio.c_cc[VTIME] = 0;
    if (tcsetattr(fd, TCSANOW, &tio) != 0) {
        set_error(err, ecap, "%s: cannot set 115200 8N1: %s", path,
                  strerror(errno));
        close(fd);
        return CARD_PHYS_ERR_IO;
    }
    tcflush(fd, TCIOFLUSH);

    s = (SerialCtx *)calloc(1, sizeof *s);
    if (!s) {
        close(fd);
        set_error(err, ecap, "out of memory");
        return CARD_PHYS_ERR_IO;
    }
    s->fd = fd;
    link->ctx = s;
    link->transceive = serial_transceive;
    link->close = serial_close;
    serial_start(link);
    return CARD_PHYS_OK;
}
#endif /* _WIN32 */

/* --------------------------------------------------------------- device -- */

struct CardPhysDevice {
    CardPhysLink link;
    CardPhysSim *sim;          /* owned when the transport is sim */
    char         name[96];
    char         key_error[CARD_PHYS_ERROR_MAX];
    uint8_t      keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES];
    int          have_keys;
    int          latched;
    uint64_t     last_poll_ms;
    unsigned     interval_ms;
};

static unsigned poll_interval_from_env(void)
{
    const char *s = getenv("AGDX_CARD_PHYS_INTERVAL_MS");
    if (s && *s) {
        long v = strtol(s, NULL, 0);
        if (v >= 0 && v <= 60000) return (unsigned)v;
    }
    return 250;
}

CardPhysDevice *card_phys_open(const char *spec, const char *key_dll,
                               char *err, size_t cap)
{
    CardPhysDevice *d;
    int rc;

    if (!spec || !*spec) {
        set_error(err, cap, "empty reader specification");
        return NULL;
    }
    d = (CardPhysDevice *)calloc(1, sizeof *d);
    if (!d) {
        set_error(err, cap, "out of memory");
        return NULL;
    }
    d->interval_ms = poll_interval_from_env();

    if (strncmp(spec, "sim", 3) == 0 && (spec[3] == '\0' || spec[3] == ':')) {
        const char *path = spec[3] == ':' ? spec + 4 : NULL;
        CardPhysSim *sim;
        if (path && *path)
            sim = card_phys_sim_create_file(path, err, cap);
        else
            sim = card_phys_sim_create(NULL, 1);
        if (!sim) {
            free(d);
            return NULL;
        }
        d->sim = sim;
        d->link = card_phys_sim_link(sim);
        snprintf(d->name, sizeof d->name, "sim:%s",
                 path && *path ? path : "(memory)");
        rc = CARD_PHYS_OK;
    } else if (strncmp(spec, "pcsc", 4) == 0) {
        set_error(err, cap,
                  "this fork has no PC/SC transport; use a PN532 serial "
                  "reader or sim[:image]");
        free(d);
        return NULL;
    } else {
        const char *path = (strncmp(spec, "tty:", 4) == 0) ? spec + 4 : spec;
        snprintf(d->name, sizeof d->name, "serial:%s", path);
        rc = serial_open(path, &d->link, err, cap);
    }
    if (rc != CARD_PHYS_OK) {
        if (d->sim) card_phys_sim_destroy(d->sim);
        free(d);
        return NULL;
    }

    d->key_error[0] = '\0';
    if (key_dll && *key_dll) {
        char key_err[CARD_PHYS_ERROR_MAX];
        key_err[0] = '\0';
        if (card_phys_load_keys(key_dll, d->keys, key_err, sizeof key_err) ==
            CARD_PHYS_OK) {
            d->have_keys = 1;
        } else {
            snprintf(d->key_error, sizeof d->key_error, "%s", key_err);
        }
    } else {
        snprintf(d->key_error, sizeof d->key_error,
                 "no [Card] KeyDll; a card is identified by block 0 and its "
                 "record signature, but the Blowfish check is skipped");
    }
    return d;
}

void card_phys_close(CardPhysDevice *d)
{
    if (!d) return;
    if (d->link.close) d->link.close(d->link.ctx);
    if (d->sim) card_phys_sim_destroy(d->sim);
    free(d);
}

const char *card_phys_name(const CardPhysDevice *d)
{
    return d ? d->name : "";
}

const char *card_phys_key_error(const CardPhysDevice *d)
{
    return d ? d->key_error : "";
}

CardPhysSim *card_phys_device_sim(CardPhysDevice *d)
{
    return d ? d->sim : NULL;
}

int card_phys_poll(CardPhysDevice *d, CardPhysCard *card, int timeout_ms,
                   char *err, size_t cap)
{
    uint64_t now;
    int rc;

    if (!d || !card) {
        set_error(err, cap, "no device or card");
        return CARD_PHYS_ERR_ARG;
    }
    now = now_ms();
    if (d->interval_ms && d->last_poll_ms &&
        now - d->last_poll_ms < d->interval_ms)
        return CARD_PHYS_NO_CARD;
    d->last_poll_ms = now;

    rc = card_phys_read(&d->link, d->have_keys ? d->keys : NULL, card,
                        timeout_ms, err, cap);
    if (rc == CARD_PHYS_NO_CARD) {
        d->latched = 0;
        return rc;
    }
    if (rc != CARD_PHYS_OK) return rc;
    if (d->latched) {
        /* The card is still there.  A cabinet reads a card once; a second
         * completion would re-enter the game's registration flow.  The player
         * removes it (poll sees none, clearing the latch) and taps again. */
        return CARD_PHYS_NO_CARD;
    }
    d->latched = 1;
    return CARD_PHYS_OK;
}
