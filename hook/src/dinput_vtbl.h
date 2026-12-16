// Per-instance COM vtable clones.
//
// A COM vtable is normally a single static table shared by every instance of
// the class. Patching an entry in place therefore changes the behaviour of
// every instance in the process - including instances created by other
// components, such as winmm's joystick layer, which is built on DirectInput.
// Cloning the table first keeps the patch local to the instance we own.
#ifndef MKDX_DINPUT_VTBL_H
#define MKDX_DINPUT_VTBL_H

// Returns a heap copy of vt (n entries) with entry idx replaced by fn, or NULL
// on bad arguments/allocation failure. The original table is not modified.
void **dinput_vtbl_clone(void *const *vt, unsigned n, unsigned idx, void *fn);

#endif
