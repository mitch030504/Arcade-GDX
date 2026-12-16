// The 168-byte card block the game receives from bngrw's wait-touch callback.
// One template, shared by the virtual card (bngrw.c) and the physical reader
// path (card_phys.c), so a tapped card and a virtual insert keep the same shape.
#pragma once
#include <stdint.h>

#define CARD_BLOCK_BYTES      168
#define CARD_BLOCK_CHIP_OFF   0x1c   // 16 bytes of card identity (MIFARE block 0)
#define CARD_BLOCK_CHIP_HEX_OFF 0x2c // the same identity as 32 uppercase hex + NUL
#define CARD_BLOCK_ACCESS_OFF 0x50   // the 20-digit access code + NUL
#define CARD_BLOCK_RECORD_OFF 0x78   // "NBGICn" + the record tail

// Fills d with the cabinet's default block: the same bytes the fork has always
// handed the game before any field is overwritten.
void card_block_default(uint8_t d[CARD_BLOCK_BYTES]);
