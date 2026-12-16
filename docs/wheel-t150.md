# Thrustmaster T150 (Wine/SDL) axis setup

Static source proof (HID report descriptor + local `hid_t150` + Wine `winebus`/winmm
+ SDL2 axis order), 2026-12-16:

| Fork binding | winmm | HID usage | SDL axis | evdev | Control |
|---|---|---|---|---|---|
| `JOY0:A1` | dwXpos | X | 0 | `ABS_X` | steering |
| `JOY0:A2` | dwYpos | Y | 1 | `ABS_Y` | **brake** |
| `JOY0:A3` | dwZpos | Z | 2 | `ABS_RZ` | **accelerator** |
| `JOY0:A4` | dwRpos | RX | 3 | `ABS_THROTTLE` | clutch / unused |

So under the current Wine/SDL path the shipped `Gas = JOY0:A2~` /
`Brake = JOY0:A3~` are **swapped** for this wheel. Set:

```ini
[Bindings]
Gas = KEY:UP, PAD:RT, JOY0:A3~
Brake = KEY:DOWN, PAD:LT, JOY0:A2~
[Analog]
InvertGas = 0
InvertBrake = 0
```

`A2` stays the brake even if `hidraw` becomes accessible and Wine switches to
the HID path; the accelerator then moves to `A4` (clutch to `A3`), so re-check
`JOY0:A3/A4` after a udev change.

Pedals rest at maximum raw value; the fork's rest-aware `~` mode plus
`input_pedal_rest` handles that. Do **not** enable `InvertGas`/`InvertBrake`
(they would output full press at rest). Steering rests at 32,469 with centre
32,767, absorbed by centre learning.
