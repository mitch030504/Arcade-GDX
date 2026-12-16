#!/usr/bin/env python3
"""Checks the A6 guest patch sites against a MK_AGP3_FINAL.exe copy.

The game executable is not part of this repository, so this is a manual
verification step, not part of hook/test/run.sh:

    python3 hook/test/verify_guest_sites.py /path/to/MK_AGP3_FINAL.exe

Every assertion mirrors a byte guard or an ABI assumption in
hook/src/highres.c / highres_hook.S. It fails loudly on a different game
version instead of letting a runtime patch land on the wrong code.
"""
import struct
import sys

BASE = 0x400000
H = bytes.fromhex


def main(path):
    data = open(path, "rb").read()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    opt = pe + 24
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    secs = []
    for i in range(nsec):
        o = opt + opt_size + i * 40
        vs, va, rs, ro = struct.unpack_from("<IIII", data, o + 8)
        secs.append((va, vs, ro, rs))

    def off(va):
        rva = va - BASE
        for sva, vs, ro, rs in secs:
            if sva <= rva < sva + max(vs, rs):
                return ro + (rva - sva)
        raise SystemExit("VA %08x is not in any section" % va)

    def at(va, n):
        o = off(va)
        return data[o:o + n]

    fails = 0

    def check(name, cond, detail=""):
        nonlocal fails
        if cond:
            print("ok   %s" % name)
        else:
            fails += 1
            print("FAIL %s %s" % (name, detail))

    # ---- 1. video config callback -----------------------------------------
    # DXUT callback table stores 0x76FA00 at [renderer+0x39c]; highres.c
    # rewrites the 4-byte immediate with h_cfg.
    check("config callback store 0x83B7E0", at(0x83B7E0, 10) == H("c7869c03000000fa7600"),
          at(0x83B7E0, 10).hex())
    body = at(0x76FA00, 0x30)
    check("0x76FA00 prologue", body[:3] == H("558bec"), body[:3].hex())
    check("0x76FA00 ret 0xC (h_cfg is __stdcall 3 args)", body.endswith(H("c20c00")),
          body[-3:].hex())

    # ---- 2. water G-buffer helper ------------------------------------------
    # 0x836FC0: 6-byte prologue (trampoline), this in EDI, ret 0x1C, stack
    # [w, h, fmt, a3, a4, a5, a6].
    check("0x836FC0 prologue", at(0x836FC0, 6) == H("558bec83ec4c"), at(0x836FC0, 6).hex())
    check("0x836FC0 this in EDI", at(0x836FF3, 2) == H("8b07"), at(0x836FF3, 2).hex())
    check("0x836FC0 ret 0x1C", H("c21c00") in at(0x836FC0, 0x240))

    water_pushes = H("6a1c") + H("6800030000") + H("6850050000")
    for call in (0x407C3A, 0x407C57, 0x407C74, 0x407C91, 0x407CAE):
        check("water call %08x pushes 1360x768 fmt=28" % call,
              at(call, 1) == b"\xe8" and at(call - 18, 12) == water_pushes,
              at(call - 18, 12).hex())
    # Fixed targets stay outside the return-address range:
    # 1280x640 reflection and the 480x480 targets.
    check("reflection 1280x640 call 0x407C1D",
          at(0x407C1D, 1) == b"\xe8" and
          at(0x407C0B, 12) == H("6a2c") + H("6880020000") + H("6800050000"),
          at(0x407C0B, 12).hex())
    for call in (0x407CCB, 0x407CE8, 0x407D05):
        check("480x480 call %08x" % call,
              at(call, 1) == b"\xe8" and
              at(call - 18, 12) == H("6a1c") + H("68e0010000") + H("68e0010000"),
              at(call - 18, 12).hex())

    # ---- 3. QR preview -----------------------------------------------------
    check("0x42A4F0 prologue", at(0x42A4F0, 6) == H("558bec83ec08"), at(0x42A4F0, 6).hex())
    check("0x42A4F0 ret 0x10", at(0x42A5D4, 3) == H("c21000"), at(0x42A5D4, 3).hex())
    check("QR call 0x7F26A7", at(0x7F26A7, 1) == b"\xe8")
    check("QR call returns to 0x7F26AC", at(0x7F26AC, 2) == H("d9e8"), at(0x7F26AC, 2).hex())
    check("QR rect 536,52,288,384",
          at(0x7F2696, 17) == H("6880010000") + H("6820010000") + H("6a34") + H("6818020000"),
          at(0x7F2696, 17).hex())

    # ---- 4. d3dx10 effect entry points -------------------------------------
    check("IAT slot D3DX10CreateEffectFromFileW", struct.unpack("<I", at(0x94376C, 4))[0] != 0)
    check("IAT slot D3DX10CreateEffectFromFileA", struct.unpack("<I", at(0x94377C, 4))[0] != 0)
    for va in (0x42B6EA, 0x8879BB):
        check("call *0x94376C at %08x" % va, at(va, 6) == H("ff156c379400"), at(va, 6).hex())
    check("call *0x94377C at 0x838AE1", at(0x838AE1, 6) == H("ff157c379400"),
          at(0x838AE1, 6).hex())
    # 12 pushes before the call (wrapper is _h_create_w@48): the 10th argument
    # is ppEffect. Sequence ends ... edi, esi, esi, eax.
    check("12 pushes at 0x42B6D6",
          at(0x42B6D6, 20) == H("56565756565156") + H("6800080000") + H("682ccb9900") +
          H("565650"), at(0x42B6D6, 20).hex())
    check("ppEffect (arg 9) is EDI and dereferenced after success",
          at(0x42B71C, 2) == H("8b07"), at(0x42B71C, 2).hex())
    check("12 pushes end at 0x838AE0",
          at(0x838AD2, 15) == H("5353515350525353") + H("8d85ecfeffff") + H("50"),
          at(0x838AD2, 15).hex())
    check("ppEffect (arg 9) is -0x154(%ebp) and used after success",
          at(0x838AF3, 6) == H("2385acfeffff"), at(0x838AF3, 6).hex())

    # ---- 5. config object fields -------------------------------------------
    # cfg ctor writes 1360x768 (left alone by the port: the callback overrides
    # [cfg]+0x28/+0x2C), and the screen object ctor writes 1920x1080 defaults
    # that the callback replaces with the render size.
    check("cfg ctor 0x40579F writes +0x28/+0x2C",
          at(0x40579F, 14) == H("c7432850050000") + H("c7432c00030000"),
          at(0x40579F, 14).hex())
    check("screen ctor 0x835DB8 writes +4/+8",
          at(0x835DB8, 14) == H("c7460480070000") + H("c7460838040000"),
          at(0x835DB8, 14).hex())
    check("cfg is created once at 0x76FB3B",
          at(0x76FB3B, 5) == H("e8005cc9ff"), at(0x76FB3B, 5).hex())

    print("%d failure(s)" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
