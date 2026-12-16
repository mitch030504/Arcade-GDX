/*
 * card_phys.h - the physical Banapassport / Amusement IC reader path.
 *
 * The cabinet reads a MIFARE Classic 1K card through an NXP PN53x controller:
 * InListPassiveTarget at 106 kbps type A, authenticate sector 0 with key A
 * 60 90 D0 06 32 F5, read blocks 0 and 1, and judge the record in block 1
 * (version word 0x0200, "NBGIC" + generation digit, an eight-byte Blowfish
 * block, then an XOR check).  Ported from the main project's
 * systemes3recomp/src/runtime/card_phys.c; the measured model is
 * systemes3recomp/docs/banapassport.md.
 *
 * The transport is a seam (CardPhysLink): framing, checksums, ACK/NACK and
 * retries belong to the transport; this file speaks the PN53x command set.
 * Three transports exist:
 *
 *   sim          a simulated PN53x over a MIFARE Classic 1K image. Always
 *                compiled, needs no hardware, and is what the host tests and
 *                a no-reader machine use.  sim:<path> is file-backed, so the
 *                image (and writes to it) survive between runs.
 *   serial       PN532 HSU on a tty (POSIX) or a COM port (Win32), 115200 8N1.
 *                This is the real-reader path; it needs a PN532 module.
 *   pcsc         not compiled in this fork (the optional PC/SC transport of
 *                the main project); card_phys_open says so by name.
 *
 * The virtual Banapass (the [Card] section the settings window writes) stays
 * the default and is untouched: [Card] Reader = virtual selects it, and only
 * [Card] Reader = pn53x enters this file's path.
 *
 * Claim boundary: the card identity (block 0), the record signature, the
 * generation and the Blowfish check are read from the card.  The printed
 * 20-digit access code is not stored in blocks 0/1; it comes from [Card]
 * AccessOverride when supplied, otherwise a deterministic value derived from
 * block 0 is used and the log says so.
 */
#ifndef AGDX_CARD_PHYS_H
#define AGDX_CARD_PHYS_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define CARD_PHYS_BLOCK_BYTES  16
#define CARD_PHYS_CARD_BYTES   168
#define CARD_PHYS_UID_MAX      10
#define CARD_PHYS_ERROR_MAX    192
#define CARD_PHYS_KEY_BYTES    128
#define CARD_PHYS_GENERATIONS  8

/* MIFARE Classic 1K: 16 sectors of 4 blocks of 16 bytes. */
#define CARD_PHYS_MIFARE_BYTES 1024
#define CARD_PHYS_BLOCKS       64
#define CARD_PHYS_SECTORS      16

/* Return codes.  NO_CARD is an ordinary poll result, not a failure. */
enum {
    CARD_PHYS_OK            = 0,
    CARD_PHYS_NO_CARD       = 1,
    CARD_PHYS_ERR_ARG       = -1,
    CARD_PHYS_ERR_IO        = -2,
    CARD_PHYS_ERR_PROTO     = -3,
    CARD_PHYS_ERR_CARD      = -4,   /* present, but not a usable MIFARE card */
    CARD_PHYS_ERR_RECORD    = -5,   /* NBGIC/version/XOR check failed */
    CARD_PHYS_ERR_KEYS      = -6,   /* no usable bngrw generation table */
    CARD_PHYS_ERR_UNSUPPORTED = -7  /* no such transport / not compiled in */
};

/* [Card] Reader values.  Anything unrecognised means virtual, so a typo can
 * never silently take the player's card away. */
enum {
    CARD_READER_VIRTUAL = 0,
    CARD_READER_PN53X   = 1
};
int card_reader_mode_from_string(const char *value);

/* What one poll found. */
typedef struct CardPhysCard {
    uint8_t  uid[CARD_PHYS_UID_MAX];
    unsigned uid_len;
    uint8_t  block0[CARD_PHYS_BLOCK_BYTES];  /* manufacturer block: identity */
    uint8_t  block1[CARD_PHYS_BLOCK_BYTES];  /* the NBGIC record */
    int      have_block1;
    int      generation;                     /* -1 when not decoded */
    uint8_t  identity[CARD_PHYS_GENERATIONS];/* dword, word, byte, generation */
    int      identity_valid;
    char     record[8];                      /* "NBGIC6" or "" */
    char     access[21];                     /* 20 digits + NUL */
    int      access_derived;                 /* 1 = not supplied by the user */
} CardPhysCard;

/*
 * The transport seam.  ``transceive`` sends one PN53x command body (starting
 * 0xD4) and receives the response body (starting 0xD5).  A test provides its
 * own function and exercises the protocol without a tty.
 */
typedef struct CardPhysLink {
    void *ctx;
    int  (*transceive)(void *ctx, const uint8_t *cmd, size_t cmd_len,
                       uint8_t *resp, size_t resp_cap, int timeout_ms,
                       char *err, size_t err_cap);
    void (*close)(void *ctx);
} CardPhysLink;

typedef struct CardPhysDevice CardPhysDevice;

/*
 * Open a reader.
 *
 *   sim              an in-memory simulated PN53x with a blank cabinet card
 *   sim:PATH         the same, backed by a raw 1024-byte MIFARE image at PATH
 *                    (created blank when PATH does not exist; writes saved)
 *   /dev/ttyUSB0     PN532 HSU on that tty (POSIX host builds)
 *   tty:NAME         the same
 *   COM4             a COM port (Win32, what the loader runs on)
 *   pcsc[:reader]    refused by name in this fork
 *
 * ``key_dll`` may be NULL: the eight generation keys are then unavailable and
 * a card is identified by block 0 and its clear-text record signature only.
 * An unknown prefix or a failed open returns NULL with the reason in ``err``.
 */
CardPhysDevice *card_phys_open(const char *spec, const char *key_dll,
                               char *err, size_t cap);
void card_phys_close(CardPhysDevice *d);
const char *card_phys_name(const CardPhysDevice *d);
const char *card_phys_key_error(const CardPhysDevice *d);

/*
 * Poll for a card.  Returns CARD_PHYS_OK with ``card`` filled, CARD_PHYS_NO_CARD
 * when the field is empty (or the card already delivered has not left), or a
 * negative code.  The device throttles itself so a 60 Hz caller does not run a
 * 50 ms RF poll every frame; AGDX_CARD_PHYS_INTERVAL_MS overrides it.
 */
int card_phys_poll(CardPhysDevice *d, CardPhysCard *card, int timeout_ms,
                   char *err, size_t cap);

/*
 * Build the 168-byte bngrw block.  ``access_override`` may be NULL or a
 * 1..20-digit string.  The block starts from the shared template, then carries
 * the physical identity at +0x1c, its uppercase hex at +0x2c, the access code
 * at +0x50 and the card's "NBGICn" at +0x78.
 */
int card_phys_build_block(const CardPhysCard *card, const char *access_override,
                          uint8_t out[CARD_PHYS_CARD_BYTES],
                          char *err, size_t cap);

/* Protocol over any link; ``keys`` may be NULL when the DLL is absent. */
int card_phys_read(CardPhysLink *link,
                   const uint8_t (*keys)[CARD_PHYS_KEY_BYTES],
                   CardPhysCard *card, int timeout_ms, char *err, size_t cap);

/*
 * Authenticate the block's sector with the Namco key A and write one block.
 * ``card`` is a card this link just read (it carries the UID the reader needs).
 * Block 0 is refused by the card itself.  Returns CARD_PHYS_OK or a negative
 * code with the reason in ``err``.
 */
int card_phys_write(CardPhysLink *link, const CardPhysCard *card, unsigned block,
                    const uint8_t data[CARD_PHYS_BLOCK_BYTES],
                    char *err, size_t cap);

/*
 * Load the eight generation keys from bngrw.dll by walking its PE sections and
 * finding the "NBGIC0".."NBGIC7" table at stride 0x88.  Returns CARD_PHYS_OK,
 * CARD_PHYS_ERR_KEYS when the table is absent, or CARD_PHYS_ERR_IO.
 */
int card_phys_load_keys(const char *dll_path,
                        uint8_t keys[CARD_PHYS_GENERATIONS][CARD_PHYS_KEY_BYTES],
                        char *err, size_t cap);

/*
 * Decode block 1.  Checks the version word, the signature, the generation and
 * the XOR byte; only generations 6 and 7 satisfy all three validators the
 * retail game has (0/3/6/7, 2/5/6/7, 1/4/6/7).  A card that fails is refused
 * with CARD_PHYS_ERR_RECORD rather than presented as a usable identity.
 */
int card_phys_decode_record(const uint8_t block1[CARD_PHYS_BLOCK_BYTES],
                            const uint8_t (*keys)[CARD_PHYS_KEY_BYTES],
                            CardPhysCard *card, char *err, size_t cap);

/* Blowfish, exposed so the standard test vector can check it directly. */
#define CARD_PHYS_BF_WORDS 1042   /* 18 P + 4 * 256 S */
void card_phys_blowfish_init(uint32_t ctx[CARD_PHYS_BF_WORDS],
                             const uint8_t *key, size_t key_len);
void card_phys_blowfish_decrypt(const uint32_t ctx[CARD_PHYS_BF_WORDS],
                                uint8_t block[8]);
void card_phys_blowfish_encrypt(const uint32_t ctx[CARD_PHYS_BF_WORDS],
                                uint8_t block[8]);

/* ------------------------------------------------------- simulated PN53x - */

/* Faults a test injects; the wire-level failure modes the protocol must
 * survive.  CARD_PHYS_SIM_OK is a healthy reader. */
enum {
    CARD_PHYS_SIM_OK = 0,
    CARD_PHYS_SIM_NO_RESPONSE,   /* transport timeout, no frame at all */
    CARD_PHYS_SIM_BAD_PREFIX,    /* a well-sized frame that is not D5 ... */
    CARD_PHYS_SIM_SHORT,        /* a truncated reply */
    CARD_PHYS_SIM_AUTH_FAIL,     /* authenticate answers status 0x14 */
    CARD_PHYS_SIM_READ_FAIL,     /* read answers status 0x14 */
    CARD_PHYS_SIM_WRITE_FAIL    /* write answers status 0x14 */
};

typedef struct CardPhysSim CardPhysSim;

/*
 * A simulated PN53x over a MIFARE Classic 1K image.  ``image`` may be NULL for
 * a blank cabinet card (Namco key A in every sector, an NBGIC6 record in
 * block 1).  ``present`` is the card in the field.  Not reachable from the
 * game's configuration: a test or the sim: transport constructs it.
 */
CardPhysSim *card_phys_sim_create(const uint8_t image[CARD_PHYS_MIFARE_BYTES],
                                  int present);
/* File-backed: loads PATH, or creates a blank card there when it is absent. */
CardPhysSim *card_phys_sim_create_file(const char *path, char *err, size_t cap);
void card_phys_sim_destroy(CardPhysSim *s);
CardPhysLink card_phys_sim_link(CardPhysSim *s);
void card_phys_sim_set_present(CardPhysSim *s, int present);
void card_phys_sim_set_fault(CardPhysSim *s, int fault);
void card_phys_sim_set_sak(CardPhysSim *s, int sak);
/* Copies the raw image out (1024 bytes) and, for a file-backed sim, writes it. */
int card_phys_sim_image(const CardPhysSim *s, uint8_t out[CARD_PHYS_MIFARE_BYTES]);
int card_phys_sim_save(CardPhysSim *s, char *err, size_t cap);
int card_phys_sim_reads(const CardPhysSim *s);
int card_phys_sim_writes(const CardPhysSim *s);
/* The sim behind a device opened as sim[:PATH], or NULL for other transports. */
CardPhysSim *card_phys_device_sim(CardPhysDevice *d);

#ifdef __cplusplus
}
#endif

#endif /* AGDX_CARD_PHYS_H */
