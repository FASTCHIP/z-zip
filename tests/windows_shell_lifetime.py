"""Check COM unload decisions with the DLL pinned in this process, never Explorer."""
import argparse
import ctypes as c
from collections import Counter
from pathlib import Path

from windows_shell_menu import (CLSID, GUID, HRESULT, IID_IClassFactory, IID_IContextMenu,
                                IID_IShellExtInit, proto_qi, proto_ul)

P = c.c_void_p
IID = c.POINTER(GUID)
OUT = c.POINTER(P)
Create = c.WINFUNCTYPE(HRESULT, P, P, IID, OUT)
Lock = c.WINFUNCTYPE(HRESULT, P, c.c_int)
Command = c.WINFUNCTYPE(HRESULT, P, c.c_size_t, c.c_uint, P, P, c.c_uint)
S_OK, S_FALSE = 0, 1
E_NOINTERFACE = 0x80004002
E_INVALIDARG = 0x80070057


def call(obj, slot, prototype, *args):
    vt = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    return prototype(vt[slot])(obj, *args)


def expect(hr, expected=S_OK):
    if hr & 0xffffffff != expected:
        raise RuntimeError(f'HRESULT {hr & 0xffffffff:#x}, expected {expected:#x}')


def release(obj):
    call(obj, 2, proto_ul)


def run(path, cycles):
    dll = c.WinDLL(str(path.resolve()))
    dll.DllGetClassObject.argtypes = [IID, IID, OUT]
    dll.DllGetClassObject.restype = HRESULT
    dll.DllCanUnloadNow.argtypes = []
    dll.DllCanUnloadNow.restype = HRESULT
    failures = Counter()
    count = 0

    def check(label, expected):
        nonlocal count
        count += 1
        actual = dll.DllCanUnloadNow()
        if actual != expected:
            failures[label, actual, expected] += 1

    def factory():
        f = P()
        expect(dll.DllGetClassObject(CLSID, IID_IClassFactory, c.byref(f)))
        return f

    def create(f):
        item = P()
        expect(call(f, 3, Create, None, IID_IShellExtInit, c.byref(item)))
        return item

    for _ in range(cycles):
        check('idle', S_OK)
        rejected = P()
        expect(dll.DllGetClassObject(CLSID, IID_IContextMenu, c.byref(rejected)), E_NOINTERFACE)
        check('failed factory QI', S_OK)
        f = factory()
        check('factory only', S_FALSE)
        for step, lock in enumerate((True, True, False, False)):
            expect(call(f, 4, Lock, lock))
            check(f'lock step {step}', S_FALSE)
        item = create(f)
        release(f)
        check('init only', S_FALSE)
        menu = P()
        expect(call(item, 0, proto_qi, IID_IContextMenu, c.byref(menu)))
        release(item)
        check('menu only', S_FALSE)
        buf = c.create_unicode_buffer(128)
        # No QueryContextMenu yet, so command 0 is invalid. The interface is still live.
        expect(call(menu, 5, Command, 0, 4, None, buf, len(buf)), E_INVALIDARG)
        check('after GetCommandString', S_FALSE)
        release(menu)
        check('final release', S_OK)
    print(f'{cycles} cycles: {count} unload decisions, {sum(failures.values())} mismatches')
    a, b = factory(), factory()
    expect(call(a, 3, Create, None, IID_IClassFactory, c.byref(rejected)), E_NOINTERFACE)
    x, y = create(a), create(b)
    expect(call(y, 0, proto_qi, IID_IClassFactory, c.byref(rejected)), E_NOINTERFACE)
    call(x, 1, proto_ul)
    release(a)
    release(x)
    release(y)
    check('second factory and retained object', S_FALSE)
    release(b)
    check('retained object', S_FALSE)
    release(x)
    check('all released', S_OK)
    a, b = factory(), factory()
    release(b)
    check('first factory', S_FALSE)
    release(a)
    check('no factories', S_OK)
    # Explicit locks must outlive the factory that took them. Otherwise
    # a LockServer implementation doing nothing could pass the test above.
    for lock, label, wanted in ((True, 'lock only', S_FALSE),
                                (True, 'two locks only', S_FALSE),
                                (False, 'one remaining lock', S_FALSE),
                                (False, 'last unlock', S_OK)):
        f = factory()
        expect(call(f, 4, Lock, lock))
        release(f)
        check(label, wanted)
    for (name, actual, wanted), n in failures.items():
        print(f'{name}: got {actual}, expected {wanted} ({n} times)')
    print(f'Total: {count} checks, {sum(failures.values())} mismatches')
    return int(bool(failures))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dll', type=Path, required=True)
    ap.add_argument('--cycles', type=int, default=1000)
    args = ap.parse_args()
    if args.cycles < 1:
        ap.error('cycles must be positive')
    raise SystemExit(run(args.dll, args.cycles))
