/*
 * card_phys_test.c - the physical Banapassport reader path, without hardware.
 *
 * The reader protocol is exercised through CardPhysLink: the simulated PN53x
 * over a MIFARE Classic 1K image for discovery, presence, auth, block
 * read/write and every injected fault, and a real pty for the serial
 * transport's framing.  No game image, GPU, COM port or real reader is needed.
 *
 * Coverage:
 *   1. Blowfish against the standard vector (all-zero key/plaintext)
 *   2. sim: InListPassiveTarget -> authenticate -> read block 0/1 -> release
 *   3. no card, wrong key, wrong SAK, a record that is not NBGIC, a bad XOR
 *      byte and a generation the game's validators reject
 *   4. block write: authenticate -> write -> image changed; block 0 refused;
 *      a write without auth refused; an out-of-range block refused
 *   5. injected faults: no response (timeout), a bad prefix, a short reply,
 *      auth/read/write status failures
 *   6. the bngrw generation table scanner (8 x 0x88, synthetic file)
 *   7. the 168-byte block: physical identity at +0x1c, hex at +0x2c, access
 *      code at +0x50, "NBGICn" at +0x78; a user access code overrides
 *   8. file-backed sim: writes persist across a reload of the image
 *   9. the device's tap latch: one delivery per insertion, a removal re-arms
 *  10. [Card] Reader parsing: only "pn53x" leaves the virtual default
 *  11. the real serial transport on a pty, including framing and wake-up
 *
 * Explicit if/return checks, not assert(), so -DNDEBUG cannot hide a failure.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "card_phys.h"
#include "card_block.h"

static int fails;
static int checks;

#define CHECK(cond) do { checks++; if (!(cond)) { \
    fprintf(stderr, "FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); fails++; } } while (0)

#define CHECK_EQ_INT(a, b) do { long _a = (long)(a), _b = (long)(b); checks++; \
    if (_a != _b) { fprintf(stderr, "FAIL %s:%d  %s=%ld, expected %s=%ld\n", \
        __FILE__, __LINE__, #a, _a, #b, _b); fails++; } } while (0)

/* --------------------------------------------------------------- helpers - */

static void make_keys(uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES])
{
    int g, i;
    for (g = 0; g < CARD_PHYS_GENERATIONS; g++)
        for (i = 0; i < CARD_PHYS_KEY_BYTES; i++)
            keys[g][i] = (uint8_t)(g * 31 + i * 7 + 3);
}

/* Build a block 1 the way the cabinet's card would: version, signature,
 * generation, then the eight-byte Blowfish block over the identity. */
static void mint_record(uint8_t block1[16], int generation,
                        uint32_t id, uint16_t word, uint8_t byte,
                        const uint8_t (*keys)[CARD_PHYS_KEY_BYTES],
                        int break_xor)
{
    uint32_t ctx[CARD_PHYS_BF_WORDS];
    uint8_t plain[8];
    int i;

    memset(block1, 0, 16);
    block1[0] = 0x00;
    block1[1] = 0x02;
    memcpy(block1 + 2, "NBGIC", 5);
    block1[7] = (uint8_t)('0' + generation);

    plain[0] = (uint8_t)id;
    plain[1] = (uint8_t)(id >> 8);
    plain[2] = (uint8_t)(id >> 16);
    plain[3] = (uint8_t)(id >> 24);
    plain[4] = (uint8_t)word;
    plain[5] = (uint8_t)(word >> 8);
    plain[6] = byte;
    plain[7] = 0;
    for (i = 0; i < 7; i++) plain[7] ^= plain[i];
    if (break_xor) plain[7] ^= 0xFF;

    memcpy(block1 + 8, plain, 8);
    card_phys_blowfish_init(ctx, keys[generation], CARD_PHYS_KEY_BYTES);
    card_phys_blowfish_encrypt(ctx, block1 + 8);
}

static void default_block0(uint8_t block0[16])
{
    memset(block0, 0, 16);
    block0[0] = 0x3E; block0[1] = 0x86; block0[2] = 0xD0; block0[3] = 0x2D;
    block0[4] = 0x2D;                    /* BCC */
    block0[5] = 0x08;                    /* SAK */
    block0[6] = 0x04; block0[7] = 0x00;  /* ATQA */
}

static void path_join(char *out, size_t cap, const char *dir, const char *name)
{
    snprintf(out, cap, "%s/%s", dir, name);
}

/* --------------------------------------------------------------- tests --- */

static void test_blowfish(void)
{
    uint32_t ctx[CARD_PHYS_BF_WORDS];
    uint8_t key[8] = { 0 };
    uint8_t block[8] = { 0 };
    static const uint8_t want[8] = {
        0x45, 0x97, 0xF9, 0x4E, 0x78, 0xDD, 0x98, 0x61
    };

    /* The standard vector is the big-endian pair 4EF99745 6198DD78; the
     * byte API stores the little-endian dwords bngrw's code uses. */
    card_phys_blowfish_init(ctx, key, sizeof key);
    card_phys_blowfish_encrypt(ctx, block);
    CHECK(memcmp(block, want, sizeof want) == 0);
    card_phys_blowfish_decrypt(ctx, block);
    CHECK(memcmp(block, (uint8_t[8]){0}, 8) == 0);
}

static void test_sim_read(void)
{
    uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES];
    uint8_t image[CARD_PHYS_MIFARE_BYTES], block1[16];
    CardPhysSim *sim;
    CardPhysLink link;
    CardPhysCard card;
    char err[CARD_PHYS_ERROR_MAX];
    int rc;

    make_keys(keys);
    memset(image, 0, sizeof image);
    /* A sim from a blank image first: presence, UID and the clear record. */
    sim = card_phys_sim_create(NULL, 1);
    CHECK(sim != NULL);
    if (!sim) return;
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    CHECK_EQ_INT(card.uid_len, 4);
    CHECK(card.uid[0] == 0x3E && card.uid[1] == 0x86 &&
          card.uid[2] == 0xD0 && card.uid[3] == 0x2D);
    CHECK_EQ_INT(card.generation, 6);
    CHECK(strcmp(card.record, "NBGIC6") == 0);
    CHECK_EQ_INT(card.identity_valid, 0);   /* no keys: no cipher check */

    /* Empty field. */
    card_phys_sim_set_present(sim, 0);
    err[0] = '\0';
    rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_NO_CARD);
    card_phys_sim_set_present(sim, 1);
    card_phys_sim_destroy(sim);

    /* A minted record read with the generation keys. */
    mint_record(block1, 6, 0x12345678u, 0xBEEFu, 0x42, keys, 0);
    sim = card_phys_sim_create(NULL, 1);
    CHECK(sim != NULL);
    if (!sim) return;
    {
        uint8_t got[CARD_PHYS_MIFARE_BYTES];
        CHECK_EQ_INT(card_phys_sim_image(sim, got), CARD_PHYS_OK);
        memcpy(got + 16, block1, 16);
        card_phys_sim_destroy(sim);
        sim = card_phys_sim_create(got, 1);
        CHECK(sim != NULL);
        if (!sim) return;
    }
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, keys, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    CHECK_EQ_INT(card.generation, 6);
    CHECK_EQ_INT(card.identity_valid, 1);
    CHECK(card.identity[0] == 0x78 && card.identity[1] == 0x56 &&
          card.identity[2] == 0x34 && card.identity[3] == 0x12);
    CHECK(card.identity[4] == 0xEF && card.identity[5] == 0xBE);
    CHECK(card.identity[6] == 0x42);
    card_phys_sim_destroy(sim);
}

static void test_sim_failures(void)
{
    uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES];
    uint8_t block0[16], block1[16], image[CARD_PHYS_MIFARE_BYTES];
    CardPhysSim *sim;
    CardPhysLink link;
    CardPhysCard card;
    char err[CARD_PHYS_ERROR_MAX];
    int rc;

    make_keys(keys);
    default_block0(block0);
    mint_record(block1, 6, 1, 2, 3, keys, 0);
    err[0] = '\0';

    /* The Namco key is not the card's: corrupt sector 0's trailer key A. */
    sim = card_phys_sim_create(NULL, 1);
    CHECK(sim != NULL);
    if (!sim) return;
    CHECK_EQ_INT(card_phys_sim_image(sim, image), CARD_PHYS_OK);
    image[3 * 16] ^= 0xFF;
    card_phys_sim_destroy(sim);
    sim = card_phys_sim_create(image, 1);
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_CARD);
    CHECK(strstr(err, "authentication") != NULL);
    card_phys_sim_destroy(sim);

    /* A FeliCa or other SAK is not the cabinet's MIFARE Classic 1K. */
    sim = card_phys_sim_create(NULL, 1);
    card_phys_sim_set_sak(sim, 0x18);
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_CARD);
    CHECK(strstr(err, "SAK") != NULL);
    card_phys_sim_destroy(sim);

    /* A MIFARE card that is not a Banapassport record. */
    sim = card_phys_sim_create(NULL, 1);
    CHECK_EQ_INT(card_phys_sim_image(sim, image), CARD_PHYS_OK);
    memcpy(image + 16, "NOTACARDXXXXXXXX", 16);
    card_phys_sim_destroy(sim);
    sim = card_phys_sim_create(image, 1);
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_RECORD);
    card_phys_sim_destroy(sim);

    /* Signature and version are right; the cipher or the XOR byte is wrong. */
    memset(image, 0, sizeof image);
    sim = card_phys_sim_create(NULL, 1);
    CHECK_EQ_INT(card_phys_sim_image(sim, image), CARD_PHYS_OK);
    card_phys_sim_destroy(sim);
    mint_record(block1, 6, 1, 2, 3, keys, 1);
    memcpy(image + 16, block1, 16);
    sim = card_phys_sim_create(image, 1);
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, keys, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_RECORD);
    CHECK(strstr(err, "XOR") != NULL);
    card_phys_sim_destroy(sim);

    /* Generation 3 passes one validator but not the other two. */
    mint_record(block1, 3, 1, 2, 3, keys, 0);
    memcpy(image + 16, block1, 16);
    sim = card_phys_sim_create(image, 1);
    link = card_phys_sim_link(sim);
    err[0] = '\0';
    rc = card_phys_read(&link, keys, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_RECORD);
    CHECK(strstr(err, "generation") != NULL);
    card_phys_sim_destroy(sim);
}

static void test_sim_write(void)
{
    uint8_t image[CARD_PHYS_MIFARE_BYTES];
    uint8_t data[CARD_PHYS_BLOCK_BYTES];
    uint8_t raw[64];
    CardPhysSim *sim;
    CardPhysLink link;
    CardPhysCard card;
    char err[CARD_PHYS_ERROR_MAX];
    int i, rc;

    for (i = 0; i < 16; i++) data[i] = (uint8_t)(0xA0 + i);
    sim = card_phys_sim_create(NULL, 1);
    CHECK(sim != NULL);
    if (!sim) return;
    link = card_phys_sim_link(sim);

    /* A write before any authenticate is refused by the card. */
    {
        uint8_t cmd[5 + 16];
        cmd[0] = 0xD4; cmd[1] = 0x40; cmd[2] = 0x01;
        cmd[3] = 0xA0; cmd[4] = 2;
        memcpy(cmd + 5, data, 16);
        rc = link.transceive(link.ctx, cmd, sizeof cmd, raw, sizeof raw, 50,
                             err, sizeof err);
        CHECK_EQ_INT(rc, 3);
        CHECK(raw[2] == 0x14);
    }

    err[0] = '\0';
    rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    if (rc != CARD_PHYS_OK) { card_phys_sim_destroy(sim); return; }

    err[0] = '\0';
    rc = card_phys_write(&link, &card, 2, data, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    CHECK_EQ_INT(card_phys_sim_writes(sim), 1);
    CHECK_EQ_INT(card_phys_sim_image(sim, image), CARD_PHYS_OK);
    CHECK(memcmp(image + 2 * 16, data, 16) == 0);

    /* Block 0 is the manufacturer block: the card refuses the write. */
    err[0] = '\0';
    rc = card_phys_write(&link, &card, 0, data, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_CARD);

    /* Outside a 1K card is an argument error before the wire. */
    err[0] = '\0';
    rc = card_phys_write(&link, &card, CARD_PHYS_BLOCKS, data, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_ARG);
    card_phys_sim_destroy(sim);
}

static void test_sim_faults(void)
{
    static const struct {
        int fault;
        int want;
        const char *text;
    } cases[] = {
        { CARD_PHYS_SIM_NO_RESPONSE, CARD_PHYS_ERR_IO,    "timeout" },
        { CARD_PHYS_SIM_BAD_PREFIX,  CARD_PHYS_ERR_PROTO, "PN53x" },
        { CARD_PHYS_SIM_SHORT,       CARD_PHYS_ERR_PROTO, "malformed" },
        { CARD_PHYS_SIM_AUTH_FAIL,   CARD_PHYS_ERR_CARD,  "authentication" },
        { CARD_PHYS_SIM_READ_FAIL,   CARD_PHYS_ERR_CARD,  "read" },
    };
    size_t i;

    for (i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        CardPhysSim *sim = card_phys_sim_create(NULL, 1);
        CardPhysLink link;
        CardPhysCard card;
        char err[CARD_PHYS_ERROR_MAX];
        int rc;
        CHECK(sim != NULL);
        if (!sim) return;
        card_phys_sim_set_fault(sim, cases[i].fault);
        link = card_phys_sim_link(sim);
        err[0] = '\0';
        rc = card_phys_read(&link, NULL, &card, 50, err, sizeof err);
        CHECK_EQ_INT(rc, cases[i].want);
        if (!strstr(err, cases[i].text))
            fprintf(stderr, "FAIL fault %d: err \"%s\" lacks \"%s\"\n",
                    cases[i].fault, err, cases[i].text);
        CHECK(strstr(err, cases[i].text) != NULL);
        card_phys_sim_destroy(sim);
    }

    /* A write that the card rejects surfaces as a card error. */
    {
        CardPhysSim *sim = card_phys_sim_create(NULL, 1);
        CardPhysLink link;
        CardPhysCard card;
        uint8_t data[CARD_PHYS_BLOCK_BYTES] = { 0 };
        char err[CARD_PHYS_ERROR_MAX];
        int rc;
        CHECK(sim != NULL);
        if (!sim) return;
        link = card_phys_sim_link(sim);
        CHECK_EQ_INT(card_phys_read(&link, NULL, &card, 50, err, sizeof err),
                     CARD_PHYS_OK);
        card_phys_sim_set_fault(sim, CARD_PHYS_SIM_WRITE_FAIL);
        err[0] = '\0';
        rc = card_phys_write(&link, &card, 2, data, err, sizeof err);
        CHECK_EQ_INT(rc, CARD_PHYS_ERR_CARD);
        CHECK(strstr(err, "write") != NULL);
        card_phys_sim_destroy(sim);
    }
}

static void test_build_block(void)
{
    CardPhysCard card;
    uint8_t out[CARD_PHYS_CARD_BYTES];
    char err[CARD_PHYS_ERROR_MAX];
    int i, rc;

    memset(&card, 0, sizeof card);
    default_block0(card.block0);
    card.generation = 6;
    card.identity_valid = 1;
    strcpy(card.record, "NBGIC6");

    err[0] = '\0';
    rc = card_phys_build_block(&card, NULL, out, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    CHECK(memcmp(out + CARD_BLOCK_CHIP_OFF, card.block0, 16) == 0);
    CHECK(memcmp(out + CARD_BLOCK_CHIP_HEX_OFF,
                 "3E86D02D2D0804000000000000000000", 32) == 0);
    CHECK(strcmp((const char *)out + CARD_BLOCK_CHIP_HEX_OFF,
                 "3E86D02D2D0804000000000000000000") == 0);
    /* The derived access code is 20 digits. */
    {
        const char *a = (const char *)out + CARD_BLOCK_ACCESS_OFF;
        CHECK_EQ_INT(strlen(a), 20);
        for (i = 0; i < 20; i++) CHECK(a[i] >= '0' && a[i] <= '9');
    }
    CHECK(memcmp(out + CARD_BLOCK_RECORD_OFF, "NBGIC6", 6) == 0);

    /* A supplied access code wins. */
    rc = card_phys_build_block(&card, "12345678901234567890", out, err,
                               sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    CHECK(strcmp((const char *)out + CARD_BLOCK_ACCESS_OFF,
                 "12345678901234567890") == 0);

    /* Two different cards get two different derived codes. */
    {
        uint8_t out2[CARD_PHYS_CARD_BYTES];
        CardPhysCard other = card;
        other.block0[0] ^= 0xFF;
        CHECK_EQ_INT(card_phys_build_block(&other, NULL, out2, err,
                                           sizeof err), CARD_PHYS_OK);
        CHECK(strcmp((const char *)out + CARD_BLOCK_ACCESS_OFF,
                     (const char *)out2 + CARD_BLOCK_ACCESS_OFF) != 0);
    }

    /* The default template is the fork's long-standing card shape. */
    card_block_default(out);
    CHECK(out[0] == 0x01 && out[12] == 0x92 && out[0x1C] == 0x7F &&
          out[0x78] == 0x00);
}

static void test_key_scanner(const char *dir)
{
    uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES];
    uint8_t got[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES];
    uint8_t blob[0x100 + CARD_PHYS_GENERATIONS * 0x88];
    char path[600], err[CARD_PHYS_ERROR_MAX];
    FILE *f;
    int g, i, rc;

    memset(blob, 0xCC, sizeof blob);
    for (g = 0; g < CARD_PHYS_GENERATIONS; g++) {
        uint8_t *e = blob + 0x100 + (size_t)g * 0x88;
        snprintf((char *)e, 8, "NBGIC%d", g);
        e[7] = 0;
        for (i = 0; i < CARD_PHYS_KEY_BYTES; i++)
            e[8 + i] = (uint8_t)(0x40 + g + i);
    }
    path_join(path, sizeof path, dir, "fake-bngrw.dll");
    f = fopen(path, "wb");
    CHECK(f != NULL);
    if (!f) return;
    CHECK(fwrite(blob, 1, sizeof blob, f) == sizeof blob);
    fclose(f);

    err[0] = '\0';
    rc = card_phys_load_keys(path, got, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    for (g = 0; g < CARD_PHYS_GENERATIONS; g++)
        for (i = 0; i < CARD_PHYS_KEY_BYTES; i++)
            if (got[g][i] != (uint8_t)(0x40 + g + i)) {
                fprintf(stderr, "FAIL key %d byte %d is %02X\n", g, i,
                        got[g][i]);
                fails++;
                g = CARD_PHYS_GENERATIONS;
                break;
            }

    /* A file without the table is refused by name, not guessed at. */
    path_join(path, sizeof path, dir, "not-bngrw.dll");
    f = fopen(path, "wb");
    if (f) {
        CHECK(fwrite("not a card library", 1, 18, f) == 18);
        fclose(f);
    }
    err[0] = '\0';
    rc = card_phys_load_keys(path, keys, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_ERR_KEYS);
    CHECK(strstr(err, "NBGIC") != NULL);
    (void)keys;
}

static void test_file_backed(const char *dir)
{
    uint8_t data[CARD_PHYS_BLOCK_BYTES];
    uint8_t image[CARD_PHYS_MIFARE_BYTES];
    char path[600], err[CARD_PHYS_ERROR_MAX];
    CardPhysSim *sim;
    CardPhysLink link;
    CardPhysCard card;
    CardPhysDevice *dev;
    int i;

    for (i = 0; i < 16; i++) data[i] = (uint8_t)(0x10 + i);
    path_join(path, sizeof path, dir, "card.mfd");
    remove(path);

    /* A missing image is created blank, with the Namco keys in place. */
    sim = card_phys_sim_create_file(path, err, sizeof err);
    CHECK(sim != NULL);
    if (!sim) { fprintf(stderr, "sim file: %s\n", err); return; }
    link = card_phys_sim_link(sim);
    CHECK_EQ_INT(card_phys_read(&link, NULL, &card, 50, err, sizeof err),
                 CARD_PHYS_OK);
    CHECK_EQ_INT(card_phys_write(&link, &card, 2, data, err, sizeof err),
                 CARD_PHYS_OK);
    card_phys_sim_destroy(sim);

    /* A new process (a new sim over the same file) sees the write. */
    sim = card_phys_sim_create_file(path, err, sizeof err);
    CHECK(sim != NULL);
    if (!sim) return;
    CHECK_EQ_INT(card_phys_sim_image(sim, image), CARD_PHYS_OK);
    CHECK(memcmp(image + 2 * 16, data, 16) == 0);
    card_phys_sim_destroy(sim);

    /* The sim: transport goes through the same public device API. */
    {
        char spec[700];
        snprintf(spec, sizeof spec, "sim:%s", path);
        dev = card_phys_open(spec, NULL, err, sizeof err);
        CHECK(dev != NULL);
        if (dev) {
            CHECK_EQ_INT(card_phys_poll(dev, &card, 50, err, sizeof err),
                         CARD_PHYS_OK);
            CHECK_EQ_INT(card_phys_poll(dev, &card, 50, err, sizeof err),
                         CARD_PHYS_NO_CARD);   /* latched until removal */
            card_phys_close(dev);
        }
    }
    remove(path);
}

static void test_device_latch(void)
{
    CardPhysDevice *dev;
    CardPhysSim *sim;
    CardPhysCard card;
    char err[CARD_PHYS_ERROR_MAX];
    int rc;

    dev = card_phys_open("sim", NULL, err, sizeof err);
    CHECK(dev != NULL);
    if (!dev) return;
    sim = card_phys_device_sim(dev);
    CHECK(sim != NULL);

    rc = card_phys_poll(dev, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    rc = card_phys_poll(dev, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_NO_CARD);       /* the same card, still there */

    card_phys_sim_set_present(sim, 0);
    rc = card_phys_poll(dev, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_NO_CARD);       /* removed: unlatches */

    card_phys_sim_set_present(sim, 1);
    rc = card_phys_poll(dev, &card, 50, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);            /* a new tap is an event */

    /* The key error says why the cipher check was skipped, by name. */
    CHECK(strstr(card_phys_key_error(dev), "KeyDll") != NULL);
    card_phys_close(dev);
}

static void test_reader_mode(void)
{
    CHECK_EQ_INT(card_reader_mode_from_string(NULL), CARD_READER_VIRTUAL);
    CHECK_EQ_INT(card_reader_mode_from_string(""), CARD_READER_VIRTUAL);
    CHECK_EQ_INT(card_reader_mode_from_string("virtual"), CARD_READER_VIRTUAL);
    CHECK_EQ_INT(card_reader_mode_from_string("pn53x"), CARD_READER_PN53X);
    CHECK_EQ_INT(card_reader_mode_from_string("PN53X"), CARD_READER_PN53X);
    CHECK_EQ_INT(card_reader_mode_from_string(" pn53x "), CARD_READER_VIRTUAL);
    CHECK_EQ_INT(card_reader_mode_from_string("typo"), CARD_READER_VIRTUAL);
}

/* ------------------------------------------------ serial transport (pty) - */

static int write_all(int fd, const uint8_t *p, size_t n)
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

static void pty_send_frame(int fd, const uint8_t *body, size_t n)
{
    uint8_t frame[300];
    uint8_t ack[6] = { 0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00 };
    size_t i;
    uint8_t sum = 0;

    write_all(fd, ack, sizeof ack);
    frame[0] = 0x00; frame[1] = 0x00; frame[2] = 0xFF;
    frame[3] = (uint8_t)n;
    frame[4] = (uint8_t)(0x100 - n);
    for (i = 0; i < n; i++) {
        frame[5 + i] = body[i];
        sum = (uint8_t)(sum + body[i]);
    }
    frame[5 + n] = (uint8_t)(0x100 - sum);
    frame[6 + n] = 0x00;
    write_all(fd, frame, n + 7);
}

static void pty_respond(int fd, const uint8_t *cmd, size_t n,
                        const uint8_t block0[16],
                        const uint8_t block1[16],
                        const uint8_t uid[4])
{
    uint8_t r[64];
    size_t rn = 0;

    memset(r, 0, sizeof r);
    if (n < 2) return;
    switch (cmd[1]) {
    case 0x14: r[0] = 0xD5; r[1] = 0x15; r[2] = 0x00; rn = 3; break;
    case 0x02:
        r[0] = 0xD5; r[1] = 0x03; r[2] = 0x32; r[3] = 0x01;
        r[4] = 0x06; r[5] = 0x07; rn = 6;
        break;
    case 0x4A:
        r[0] = 0xD5; r[1] = 0x4B; r[2] = 0x01; r[3] = 0x01;
        r[4] = 0x00; r[5] = 0x04; r[6] = 0x08; r[7] = 0x04;
        memcpy(r + 8, uid, 4); rn = 12;
        break;
    case 0x40:
        r[0] = 0xD5; r[1] = 0x41;
        if (n >= 5 && cmd[3] == 0x60) {
            r[2] = 0x00; rn = 3;
        } else if (n >= 5 && cmd[3] == 0x30) {
            r[2] = 0x00;
            memcpy(r + 3, cmd[4] == 0 ? block0 : block1, 16);
            rn = 19;
        } else {
            r[2] = 0x14; rn = 3;
        }
        break;
    case 0x52:
        r[0] = 0xD5; r[1] = 0x53; r[2] = 0x01; r[3] = 0x00; rn = 4;
        break;
    default:
        r[0] = 0xD5; r[1] = (uint8_t)(cmd[1] + 1); r[2] = 0x00; rn = 3;
        break;
    }
    pty_send_frame(fd, r, rn);
}

static void pty_reader_loop(int fd, const uint8_t block0[16],
                            const uint8_t block1[16], const uint8_t uid[4])
{
    uint8_t buf[1024];
    size_t len = 0;

    for (;;) {
        ssize_t n = read(fd, buf + len, sizeof buf - len);
        if (n < 0) {
            if (errno == EINTR) continue;
            _exit(0);
        }
        if (n == 0) _exit(0);
        len += (size_t)n;

        for (;;) {
            size_t i = 0;
            int found = 0;
            for (i = 0; i + 5 <= len; i++)
                if (buf[i] == 0x00 && buf[i + 1] == 0x00 && buf[i + 2] == 0xFF) {
                    found = 1;
                    break;
                }
            if (!found) {
                /* Keep the last two bytes: they may be the start of 00 00 FF. */
                if (len > 2) {
                    memmove(buf, buf + len - 2, 2);
                    len = 2;
                }
                break;
            }
            if (i) {
                memmove(buf, buf + i, len - i);
                len -= i;
            }
            if (len < 5) break;
            {
                unsigned body = buf[3], lcs = buf[4];
                size_t need;
                if (((body + lcs) & 0xFFu) != 0) {
                    memmove(buf, buf + 1, len - 1);
                    len--;
                    continue;
                }
                if (body == 0) {
                    need = 6;
                    if (len < need) break;
                    memmove(buf, buf + need, len - need);
                    len -= need;
                    continue;
                }
                need = 5 + body + 2;
                if (len < need) break;
                pty_respond(fd, buf + 5, body, block0, block1, uid);
                memmove(buf, buf + need, len - need);
                len -= need;
            }
        }
        if (len == sizeof buf) len = 0;
    }
}

static void test_serial_transport(const char *dir)
{
    uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES];
    uint8_t block0[16], block1[16], uid[4] = { 0x3E, 0x86, 0xD0, 0x2D };
    uint8_t blob[0x100 + CARD_PHYS_GENERATIONS * 0x88];
    CardPhysDevice *dev;
    CardPhysCard card;
    char slave[128], dll_path[600], err[CARD_PHYS_ERROR_MAX];
    int master, rc, g, i;
    pid_t child;
    FILE *f;

    make_keys(keys);
    default_block0(block0);
    mint_record(block1, 6, 0x0BADF00Du, 0x0102u, 0x03, keys, 0);

    /* The device loads generation keys from its key DLL argument; use a
     * synthetic table so this test does not need the retail DLL. */
    memset(blob, 0xCC, sizeof blob);
    for (g = 0; g < CARD_PHYS_GENERATIONS; g++) {
        uint8_t *e = blob + 0x100 + (size_t)g * 0x88;
        snprintf((char *)e, 8, "NBGIC%d", g);
        e[7] = 0;
        for (i = 0; i < CARD_PHYS_KEY_BYTES; i++) e[8 + i] = keys[g][i];
    }
    path_join(dll_path, sizeof dll_path, dir, "serial-bngrw.dll");
    f = fopen(dll_path, "wb");
    CHECK(f != NULL);
    if (!f) return;
    CHECK(fwrite(blob, 1, sizeof blob, f) == sizeof blob);
    fclose(f);

    master = posix_openpt(O_RDWR | O_NOCTTY);
    CHECK(master >= 0);
    if (master < 0) return;
    CHECK(grantpt(master) == 0);
    CHECK(unlockpt(master) == 0);
    CHECK(ptsname_r(master, slave, sizeof slave) == 0);

    child = fork();
    CHECK(child >= 0);
    if (child < 0) {
        close(master);
        return;
    }
    if (child == 0) {
        /* The child is the reader: it answers frames on the master side. */
        pty_reader_loop(master, block0, block1, uid);
        _exit(0);
    }
    close(master);

    err[0] = '\0';
    dev = card_phys_open(slave, dll_path, err, sizeof err);
    CHECK(dev != NULL);
    if (!dev) {
        fprintf(stderr, "open error: %s\n", err);
        kill(child, SIGKILL);
        waitpid(child, NULL, 0);
        return;
    }
    CHECK(card_phys_key_error(dev)[0] == '\0');
    err[0] = '\0';
    rc = card_phys_poll(dev, &card, 200, err, sizeof err);
    CHECK_EQ_INT(rc, CARD_PHYS_OK);
    if (rc != CARD_PHYS_OK) fprintf(stderr, "poll error: %s\n", err);
    CHECK_EQ_INT(card.generation, 6);
    CHECK(card.identity_valid == 1);
    CHECK(card.uid_len == 4 && memcmp(card.uid, uid, 4) == 0);
    card_phys_close(dev);
    kill(child, SIGKILL);
    waitpid(child, NULL, 0);
}

/* --------------------------------------------------------------- main ---- */

int main(void)
{
    const char *tmp = getenv("TMPDIR");
    char dir[512];

    setvbuf(stdout, NULL, _IONBF, 0);
    setvbuf(stderr, NULL, _IONBF, 0);
    setenv("AGDX_CARD_PHYS_INTERVAL_MS", "0", 1);
    unsetenv("AGDX_TRACE_CARD_PHYS");

    if (!tmp || !*tmp) tmp = "/tmp";
    snprintf(dir, sizeof dir, "%s/agdx_card_phys_XXXXXX", tmp);
    if (!mkdtemp(dir)) {
        fprintf(stderr, "FAIL: mkdtemp %s: %s\n", dir, strerror(errno));
        return 1;
    }

    test_blowfish();
    test_reader_mode();
    test_sim_read();
    test_sim_failures();
    test_sim_write();
    test_sim_faults();
    test_build_block();
    test_key_scanner(dir);
    test_file_backed(dir);
    test_device_latch();
    test_serial_transport(dir);

    {
        static const char *const files[] = {
            "fake-bngrw.dll", "not-bngrw.dll", "serial-bngrw.dll", "card.mfd"
        };
        size_t i;
        for (i = 0; i < sizeof files / sizeof files[0]; i++) {
            char p[700];
            path_join(p, sizeof p, dir, files[i]);
            remove(p);
        }
    }
    rmdir(dir);

    if (fails) {
        fprintf(stderr, "[card-phys] %d failure(s)\n", fails);
        return 1;
    }
    printf("[card-phys] %d checks, 0 failures\n", checks);
    return 0;
}
