// camera.c - NamCam camera shim for Wine.
//
// The game imports MFEnumDeviceSources from mf.dll. Wine exports it, but its
// Media Foundation has no v4l2 camera source, so it enumerates zero devices
// even when /dev/video0 exists (measured 2026-12-15: hr=0 count=0), and the
// NamCam boot check then raises E08-01.
//
// This replaces that enumeration under Wine when [General] Camera=1 with one
// IMFActivate whose IMFMediaSource serves YUY2 640x480 frames. A native feeder
// streams real v4l2 frames over 127.0.0.1:[Camera] Port; when it is absent the
// source falls back to a static test card so the game's boot gate still clears.
// Rotation/mirror are applied before each sample reaches the game.
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include "hook.h"
#include "camera_transform.h"
#include "qr.h"
#include <mfapi.h>
#include <mfidl.h>
#include <mfobjects.h>
#include <mferror.h>
#include <string.h>

#define CAM_W 640
#define CAM_H 480
#define CAM_STRIDE (CAM_W * 2)
#define CAM_BYTES (CAM_STRIDE * CAM_H)

typedef struct CamSource CamSource;
static ULONG WINAPI st_release(void *This);
typedef struct CamStream CamStream;

typedef struct { void **vt; LONG ref; } CamAct;
struct CamSource {
    void **vt; LONG ref;
    IMFMediaEventQueue *evq;
    IMFPresentationDescriptor *pd;
    IMFStreamDescriptor *sd;
    CamStream *stream;
    int started;
};
struct CamStream {
    void **vt; LONG ref;
    IMFMediaEventQueue *evq;
    CamSource *src;
    IMFMediaType *type;
};

static uint8_t g_frame[CAM_BYTES];
static uint8_t g_live[CAM_BYTES];
static SOCKET g_cam_sock = INVALID_SOCKET;
static unsigned g_cam_frames;
static QrScanState g_qr_state;
static unsigned g_qr_frames;

// SMPTE-ish bars in YUY2 so a captured frame is obviously synthetic.
static void frame_init(void)
{
    static int done;
    int x, y;
    if (done) return;
    done = 1;
    for (y = 0; y < CAM_H; y++) {
        for (x = 0; x < CAM_W; x += 2) {
            uint8_t *p = g_frame + y * CAM_STRIDE + x * 2;
            int bar = (x * 8) / CAM_W;
            static const uint8_t ys[8] = {235, 210, 170, 145, 106, 81, 41, 16};
            static const uint8_t us[8] = {128, 16, 146, 54, 184, 92, 198, 128};
            static const uint8_t vs[8] = {128, 146, 16, 184, 54, 198, 92, 128};
            p[0] = ys[bar]; p[1] = us[bar]; p[2] = ys[bar]; p[3] = vs[bar];
        }
    }
}

/* The loader cannot open the camera itself (a Win32 PE has no v4l2), so a
 * native feeder in the launcher streams YUY2 frames on 127.0.0.1:9202. When it
 * is absent the static test card is used. */
static int cam_feed_read(uint8_t *dst)
{
    int got = 0;
    if (g_cam_sock == INVALID_SOCKET) {
        WSADATA w;
        SOCKET s;
        struct sockaddr_in a;
        DWORD to = 1000;
        int port = cfg_int("Camera", "Port", 9202);
        WSAStartup(MAKEWORD(2, 2), &w);
        s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (s == INVALID_SOCKET) return 0;
        memset(&a, 0, sizeof a);
        a.sin_family = AF_INET;
        a.sin_port = htons((u_short)port);
        a.sin_addr.s_addr = htonl(0x7F000001u);
        if (connect(s, (struct sockaddr *)&a, sizeof a) != 0) { closesocket(s); return 0; }
        setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&to, sizeof to);
        g_cam_sock = s;
        hlog("camera: feeder conectado em 127.0.0.1:%d", port);
    }
    while (got < CAM_BYTES) {
        int r = recv(g_cam_sock, (char *)dst + got, CAM_BYTES - got, 0);
        if (r > 0) { got += r; continue; }
        /* A timeout before any byte is normal while ffmpeg starts or between
         * frames: keep the connection. After a partial frame it would leave
         * the stream shifted, so drop the socket and reconnect at a boundary. */
        if (r < 0 && WSAGetLastError() == WSAETIMEDOUT) {
            if (got == 0) return 0;
            closesocket(g_cam_sock); g_cam_sock = INVALID_SOCKET; return 0;
        }
        closesocket(g_cam_sock); g_cam_sock = INVALID_SOCKET; return 0;
    }
    if (++g_cam_frames <= 5 || g_cam_frames % 300 == 0)
        hlog("camera: quadro %u recebido", g_cam_frames);
    return 1;
}

/* [Camera] Mirror=1 flips horizontally and Rotation=90/180/270 rotates the
 * frame before it becomes a sample, so the portrait, the QR raw copy and the
 * preview all agree. Mirror defaults to 1 like TeknoParrot's NamCam profile
 * (a webcam facing the player reads like a mirror); the QR decoder tries all
 * eight orientations, so a mirrored frame still scans. Mirror and 180 are
 * exact on YUY2 macropixels; 90/270 must
 * keep the 640x480 media type, so the 480x640 rotated image is centred with
 * black padding and the 640-tall side cropped (lossy, documented). */
static void frame_transform(uint8_t *dst, const uint8_t *src)
{
    camera_frame_transform(dst, src, CAM_W, CAM_H,
                           cfg_int("Camera", "Rotation", 0),
                           cfg_int("Camera", "Mirror", 1));
}

/* Decode game promo QR codes from the frames the game already receives. The
 * frame is scanned after Rotation/Mirror, matching the bytes the guest sees.
 * Scanning every few frames keeps the CPU cost small; QRInterval=1 scans all.
 * The decoded allowlist index is handed to the game thread in ctrl.c, which
 * calls the game's own award routine 0x007F3C30. */
static void qr_scan_sample(const uint8_t *frame)
{
    int interval, tok;
    if (!cfg_int("Camera", "QRScan", 1)) return;
    interval = cfg_int("Camera", "QRInterval", 6);
    if (interval < 1) interval = 1;
    if (interval > 300) interval = 300;
    if (++g_qr_frames % (unsigned)interval) return;
    tok = qr_scan_yuy2(&g_qr_state, frame, CAM_W, CAM_H);
    if (tok >= 0) qr_token_found(tok);
}

// ---------------------------------------------------------------- activate
static HRESULT WINAPI act_qi(void *This, REFIID iid, void **out)
{
    if (!out) return E_POINTER;
    if (IsEqualGUID(iid, &IID_IUnknown) || IsEqualGUID(iid, &IID_IMFActivate) ||
        IsEqualGUID(iid, &IID_IMFAttributes)) {
        *out = This;
        InterlockedIncrement(&((CamAct *)This)->ref);
        return S_OK;
    }
    *out = NULL;
    return E_NOINTERFACE;
}
static ULONG WINAPI act_addref(void *This) { return (ULONG)InterlockedIncrement(&((CamAct *)This)->ref); }
static ULONG WINAPI act_release(void *This)
{
    LONG r = InterlockedDecrement(&((CamAct *)This)->ref);
    if (!r) free(This);
    return (ULONG)r;
}

static HRESULT WINAPI a_stub0(void *t) { (void)t; return E_NOTIMPL; }
static HRESULT WINAPI a_stub1(void *t, void *a) { (void)t; (void)a; return E_NOTIMPL; }
static HRESULT WINAPI a_stub2(void *t, void *a, void *b) { (void)t; (void)a; (void)b; return E_NOTIMPL; }
static HRESULT WINAPI a_stub3(void *t, void *a, void *b, void *c) { (void)t; (void)a; (void)b; (void)c; return E_NOTIMPL; }
static HRESULT WINAPI a_stub4(void *t, void *a, void *b, void *c, void *d) { (void)t; (void)a; (void)b; (void)c; (void)d; return E_NOTIMPL; }
static HRESULT WINAPI a_ok0(void *t) { (void)t; return S_OK; }
static HRESULT WINAPI a_ok1(void *t, void *a) { (void)t; (void)a; return S_OK; }
static HRESULT WINAPI a_ok2(void *t, void *a, void *b) { (void)t; (void)a; (void)b; return S_OK; }
static HRESULT WINAPI a_ok3(void *t, void *a, void *b, void *c) { (void)t; (void)a; (void)b; (void)c; return S_OK; }
static HRESULT WINAPI a_getcount(void *t, UINT32 *n) { (void)t; if (n) *n = 0; return S_OK; }

static HRESULT WINAPI act_get_alloc_string(void *This, REFGUID key, WCHAR **value, UINT32 *len)
{
    static const WCHAR path[] = L"\\\\?\\v4l2#namcam-test#1";
    size_t n = (sizeof path / sizeof path[0]) * sizeof(WCHAR);
    (void)This; (void)key;   // the game only uses the string for its log
    if (!value || !len) return E_POINTER;
    *value = (WCHAR *)CoTaskMemAlloc(n);
    if (!*value) return E_OUTOFMEMORY;
    memcpy(*value, path, n);
    *len = (UINT32)(n / sizeof(WCHAR) - 1);
    return S_OK;
}

static HRESULT cam_source_create(IMFMediaSource **out);

static HRESULT WINAPI act_activate(void *This, REFIID iid, void **out)
{
    (void)This;
    if (!out) return E_POINTER;
    /* The caller treats a failure as fatal, so log the requested IID and hand
     * out the source for any of them. */
    hlog("camera: ActivateObject iid {%08lX-%04X-%04X-%02X%02X-%02X%02X%02X%02X%02X%02X}",
         (unsigned long)iid->Data1, iid->Data2, iid->Data3, iid->Data4[0],
         iid->Data4[1], iid->Data4[2], iid->Data4[3], iid->Data4[4],
         iid->Data4[5], iid->Data4[6], iid->Data4[7]);
    return cam_source_create((IMFMediaSource **)out);
}
static HRESULT WINAPI act_shutdown(void *This) { (void)This; return S_OK; }
static HRESULT WINAPI act_detach(void *This) { (void)This; return S_OK; }

// ---------------------------------------------------------------- source
static HRESULT WINAPI src_qi(void *This, REFIID iid, void **out)
{
    if (!out) return E_POINTER;
    if (IsEqualGUID(iid, &IID_IUnknown) || IsEqualGUID(iid, &IID_IMFMediaSource) ||
        IsEqualGUID(iid, &IID_IMFMediaEventGenerator)) {
        *out = This;
        InterlockedIncrement(&((CamSource *)This)->ref);
        return S_OK;
    }
    *out = NULL;
    return E_NOINTERFACE;
}
static ULONG WINAPI src_addref(void *This) { return (ULONG)InterlockedIncrement(&((CamSource *)This)->ref); }
static ULONG WINAPI src_release(void *This)
{
    CamSource *s = This;
    LONG r = InterlockedDecrement(&s->ref);
    if (!r) {
        if (s->evq) IMFMediaEventQueue_Release(s->evq);
        if (s->pd) IMFPresentationDescriptor_Release(s->pd);
        if (s->sd) IMFStreamDescriptor_Release(s->sd);
        if (s->stream) st_release(s->stream);   /* owns it (D6) */
        free(s);
    }
    return (ULONG)r;
}
static HRESULT WINAPI src_get_event(void *This, DWORD flags, IMFMediaEvent **ev)
{
    return IMFMediaEventQueue_GetEvent(((CamSource *)This)->evq, flags, ev);
}
static HRESULT WINAPI src_begin_event(void *This, IMFAsyncCallback *cb, IUnknown *state)
{
    return IMFMediaEventQueue_BeginGetEvent(((CamSource *)This)->evq, cb, state);
}
static HRESULT WINAPI src_end_event(void *This, IMFAsyncResult *res, IMFMediaEvent **ev)
{
    return IMFMediaEventQueue_EndGetEvent(((CamSource *)This)->evq, res, ev);
}
static HRESULT WINAPI src_queue_event(void *This, IMFMediaEvent *ev)
{
    return IMFMediaEventQueue_QueueEvent(((CamSource *)This)->evq, ev);
}
static HRESULT WINAPI src_characteristics(void *This, DWORD *out)
{
    (void)This;
    if (!out) return E_POINTER;
    *out = MFMEDIASOURCE_IS_LIVE | MFMEDIASOURCE_CAN_PAUSE;
    return S_OK;
}
static HRESULT WINAPI src_create_pd(void *This, IMFPresentationDescriptor **out)
{
    CamSource *s = This;
    if (!out) return E_POINTER;
    *out = s->pd;
    IMFPresentationDescriptor_AddRef(s->pd);
    return S_OK;
}
static HRESULT WINAPI src_start(void *This, IMFPresentationDescriptor *pd,
                                const GUID *fmt, const PROPVARIANT *pos)
{
    CamSource *s = This;
    (void)pd; (void)fmt; (void)pos;
    if (!s->started) {
        IMFMediaEventQueue_QueueEventParamUnk(s->evq, MENewStream, &GUID_NULL, S_OK,
                                             (IUnknown *)s->stream);
        s->started = 1;
    }
    IMFMediaEventQueue_QueueEventParamVar(s->evq, MESourceStarted, &GUID_NULL, S_OK, NULL);
    /* Stream events belong on the stream's own event queue. */
    IMFMediaEventQueue_QueueEventParamVar(s->stream->evq, MEStreamStarted, &GUID_NULL, S_OK, NULL);
    return S_OK;
}
static HRESULT WINAPI src_stop(void *This)
{
    CamSource *s = This;
    IMFMediaEventQueue_QueueEventParamVar(s->stream->evq, MEStreamStopped, &GUID_NULL, S_OK, NULL);
    return IMFMediaEventQueue_QueueEventParamVar(s->evq, MESourceStopped, &GUID_NULL, S_OK, NULL);
}
static HRESULT WINAPI src_pause(void *This)
{
    CamSource *s = This;
    IMFMediaEventQueue_QueueEventParamVar(s->stream->evq, MEStreamPaused, &GUID_NULL, S_OK, NULL);
    return IMFMediaEventQueue_QueueEventParamVar(s->evq, MESourcePaused, &GUID_NULL, S_OK, NULL);
}
static HRESULT WINAPI src_shutdown(void *This)
{
    CamSource *s = This;
    if (g_cam_sock != INVALID_SOCKET) { closesocket(g_cam_sock); g_cam_sock = INVALID_SOCKET; }
    if (s->stream) IMFMediaEventQueue_Shutdown(s->stream->evq);
    IMFMediaEventQueue_Shutdown(s->evq);
    return S_OK;
}

// ---------------------------------------------------------------- stream
static HRESULT WINAPI st_qi(void *This, REFIID iid, void **out)
{
    if (!out) return E_POINTER;
    if (IsEqualGUID(iid, &IID_IUnknown) || IsEqualGUID(iid, &IID_IMFMediaStream) ||
        IsEqualGUID(iid, &IID_IMFMediaEventGenerator)) {
        *out = This;
        InterlockedIncrement(&((CamStream *)This)->ref);
        return S_OK;
    }
    *out = NULL;
    return E_NOINTERFACE;
}
static ULONG WINAPI st_addref(void *This) { return (ULONG)InterlockedIncrement(&((CamStream *)This)->ref); }
static ULONG WINAPI st_release(void *This)
{
    CamStream *s = This;
    LONG r = InterlockedDecrement(&s->ref);
    if (!r) {
        if (s->evq) IMFMediaEventQueue_Release(s->evq);
        if (s->type) IMFMediaType_Release(s->type);
        free(s);
    }
    return (ULONG)r;
}
static HRESULT WINAPI st_get_event(void *This, DWORD flags, IMFMediaEvent **ev)
{
    return IMFMediaEventQueue_GetEvent(((CamStream *)This)->evq, flags, ev);
}
static HRESULT WINAPI st_begin_event(void *This, IMFAsyncCallback *cb, IUnknown *state)
{
    return IMFMediaEventQueue_BeginGetEvent(((CamStream *)This)->evq, cb, state);
}
static HRESULT WINAPI st_end_event(void *This, IMFAsyncResult *res, IMFMediaEvent **ev)
{
    return IMFMediaEventQueue_EndGetEvent(((CamStream *)This)->evq, res, ev);
}
static HRESULT WINAPI st_queue_event(void *This, IMFMediaEvent *ev)
{
    return IMFMediaEventQueue_QueueEvent(((CamStream *)This)->evq, ev);
}
static HRESULT WINAPI st_get_source(void *This, IMFMediaSource **out)
{
    CamStream *s = This;
    if (!out) return E_POINTER;
    *out = (IMFMediaSource *)s->src;
    src_addref(s->src);
    return S_OK;
}
static HRESULT WINAPI st_get_sd(void *This, IMFStreamDescriptor **out)
{
    CamStream *s = This;
    if (!out) return E_POINTER;
    *out = s->src->sd;
    IMFStreamDescriptor_AddRef(s->src->sd);
    return S_OK;
}
static HRESULT WINAPI st_request_sample(void *This, IUnknown *token)
{
    CamStream *s = This;
    IMFSample *sample = NULL;
    IMFMediaBuffer *buf = NULL;
    BYTE *dst = NULL;
    HRESULT hr;
    (void)token;
    frame_init();
    hr = MFCreateSample(&sample);
    if (SUCCEEDED(hr)) hr = MFCreateMemoryBuffer(CAM_BYTES, &buf);
    if (SUCCEEDED(hr)) hr = IMFMediaBuffer_Lock(buf, &dst, NULL, NULL);
    if (SUCCEEDED(hr)) {
        const uint8_t *src = cam_feed_read(g_live) ? g_live : g_frame;
        frame_transform(dst, src);
        qr_scan_sample(dst);
        IMFMediaBuffer_Unlock(buf);
        IMFMediaBuffer_SetCurrentLength(buf, CAM_BYTES);
        IMFSample_AddBuffer(sample, buf);
        hr = IMFMediaEventQueue_QueueEventParamUnk(s->evq, MEMediaSample, &GUID_NULL,
                                                   S_OK, (IUnknown *)sample);
    }
    if (buf) IMFMediaBuffer_Release(buf);
    if (sample) IMFSample_Release(sample);
    return hr;
}

// ---------------------------------------------------------------- tables
static void *g_act_vtbl[36];
static void *g_src_vtbl[13];
static void *g_st_vtbl[10];

static void cam_tables_init(void)
{
    if (g_act_vtbl[0]) return;
    g_act_vtbl[0] = act_qi; g_act_vtbl[1] = act_addref; g_act_vtbl[2] = act_release;
    g_act_vtbl[3] = a_stub3;  g_act_vtbl[4] = a_stub2;  g_act_vtbl[5] = a_stub3;
    g_act_vtbl[6] = a_stub3;  g_act_vtbl[7] = a_stub2;  g_act_vtbl[8] = a_stub2;
    g_act_vtbl[9] = a_stub2;  g_act_vtbl[10] = a_stub2; g_act_vtbl[11] = a_stub2;
    g_act_vtbl[12] = a_stub4; g_act_vtbl[13] = act_get_alloc_string;
    g_act_vtbl[14] = a_stub2; g_act_vtbl[15] = a_stub4; g_act_vtbl[16] = a_stub3;
    g_act_vtbl[17] = a_stub3; g_act_vtbl[18] = a_ok2;   g_act_vtbl[19] = a_ok1;
    g_act_vtbl[20] = a_ok0;   g_act_vtbl[21] = a_ok2;   g_act_vtbl[22] = a_ok2;
    g_act_vtbl[23] = a_ok2;   g_act_vtbl[24] = a_ok2;   g_act_vtbl[25] = a_ok2;
    g_act_vtbl[26] = a_ok3;   g_act_vtbl[27] = a_ok2;   g_act_vtbl[28] = a_ok0;
    g_act_vtbl[29] = a_ok0;   g_act_vtbl[30] = a_getcount;
    g_act_vtbl[31] = a_stub3; g_act_vtbl[32] = a_ok1;
    g_act_vtbl[33] = act_activate; g_act_vtbl[34] = act_shutdown; g_act_vtbl[35] = act_detach;

    g_src_vtbl[0] = src_qi; g_src_vtbl[1] = src_addref; g_src_vtbl[2] = src_release;
    g_src_vtbl[3] = src_get_event; g_src_vtbl[4] = src_begin_event;
    g_src_vtbl[5] = src_end_event; g_src_vtbl[6] = src_queue_event;
    g_src_vtbl[7] = src_characteristics; g_src_vtbl[8] = src_create_pd;
    g_src_vtbl[9] = src_start; g_src_vtbl[10] = src_stop;
    g_src_vtbl[11] = src_pause; g_src_vtbl[12] = src_shutdown;

    g_st_vtbl[0] = st_qi; g_st_vtbl[1] = st_addref; g_st_vtbl[2] = st_release;
    g_st_vtbl[3] = st_get_event; g_st_vtbl[4] = st_begin_event;
    g_st_vtbl[5] = st_end_event; g_st_vtbl[6] = st_queue_event;
    g_st_vtbl[7] = st_get_source; g_st_vtbl[8] = st_get_sd;
    g_st_vtbl[9] = st_request_sample;
}

static HRESULT make_type(IMFMediaType **out)
{
    IMFMediaType *t = NULL;
    HRESULT hr = MFCreateMediaType(&t);
    if (FAILED(hr)) return hr;
    if (FAILED(IMFMediaType_SetGUID(t, &MF_MT_MAJOR_TYPE, &MFMediaType_Video)) ||
        FAILED(IMFMediaType_SetGUID(t, &MF_MT_SUBTYPE, &MFVideoFormat_YUY2)) ||
        FAILED(IMFMediaType_SetUINT64(t, &MF_MT_FRAME_SIZE, ((UINT64)CAM_W << 32) | CAM_H)) ||
        FAILED(IMFMediaType_SetUINT32(t, &MF_MT_DEFAULT_STRIDE, CAM_STRIDE))) {
        IMFMediaType_Release(t);
        return E_FAIL;
    }
    IMFMediaType_SetUINT64(t, &MF_MT_FRAME_RATE, ((UINT64)30 << 32) | 1);
    IMFMediaType_SetUINT32(t, &MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
    IMFMediaType_SetUINT32(t, &MF_MT_ALL_SAMPLES_INDEPENDENT, 1);
    *out = t;
    return S_OK;
}

HRESULT cam_source_create(IMFMediaSource **out)
{
    CamSource *s;
    CamStream *st;
    IMFMediaType *type = NULL;
    IMFMediaTypeHandler *h = NULL;
    HRESULT hr;
    int step = 0;

    if (!out) return E_POINTER;
    cam_tables_init();
    s = (CamSource *)calloc(1, sizeof *s);
    st = (CamStream *)calloc(1, sizeof *st);
    if (!s || !st) { free(s); free(st); return E_OUTOFMEMORY; }

    s->vt = g_src_vtbl; s->ref = 1;
    st->vt = g_st_vtbl; st->ref = 1;
    st->src = s;
    s->stream = st;

    step = 1; hr = MFCreateEventQueue(&s->evq);
    if (FAILED(hr)) goto fail;
    step = 2; hr = MFCreateEventQueue(&st->evq);
    if (FAILED(hr)) goto fail;
    step = 3; hr = make_type(&type);
    if (FAILED(hr)) goto fail;
    st->type = type; IMFMediaType_AddRef(type);

    step = 4; hr = MFCreateStreamDescriptor(0, 1, &type, &s->sd);
    if (FAILED(hr)) goto fail;
    step = 5; hr = IMFStreamDescriptor_GetMediaTypeHandler(s->sd, &h);
    if (FAILED(hr)) goto fail;
    step = 6; hr = IMFMediaTypeHandler_SetCurrentMediaType(h, type);
    if (FAILED(hr)) goto fail;
    IMFMediaTypeHandler_Release(h); h = NULL;
    step = 7; hr = MFCreatePresentationDescriptor(1, &s->sd, &s->pd);
    if (FAILED(hr)) goto fail;
    step = 8; hr = IMFPresentationDescriptor_SelectStream(s->pd, 0);
    if (FAILED(hr)) goto fail;

    hlog("camera: fonte virtual criada (YUY2 640x480)");
    IMFMediaType_Release(type);   /* the stream and descriptor hold their own */
    *out = (IMFMediaSource *)s;
    return S_OK;

fail:
    if (h) IMFMediaTypeHandler_Release(h);
    if (type) IMFMediaType_Release(type);
    hlog("camera: falha ao criar a fonte virtual na etapa %d (%08lx)", step, (unsigned long)hr);
    st_release(st);
    src_release(s);
    return hr;
}

// ---------------------------------------------------------------- hooks
static HRESULT (WINAPI *o_MFEnumDeviceSources)(IMFAttributes *, IMFActivate ***, UINT32 *);

static HRESULT WINAPI h_MFEnumDeviceSources(IMFAttributes *attrs, IMFActivate ***devices, UINT32 *count)
{
    CamAct *a;
    IMFActivate **arr;
    (void)attrs;
    cam_tables_init();
    if (!attrs) return E_INVALIDARG;
    if (!devices || !count) return E_POINTER;
    arr = (IMFActivate **)CoTaskMemAlloc(sizeof *arr);
    a = (CamAct *)calloc(1, sizeof *a);
    if (!arr || !a) { CoTaskMemFree(arr); free(a); return E_OUTOFMEMORY; }
    a->vt = g_act_vtbl;
    a->ref = 1;
    arr[0] = (IMFActivate *)a;
    *devices = arr;
    *count = 1;
    hlog("camera: MFEnumDeviceSources -> 1 dispositivo virtual");
    return S_OK;
}

int camera_hooks(HMODULE exe)
{
    if (!cfg_int("General", "Camera", 0)) return 0;
    if (!GetProcAddress(GetModuleHandleA("ntdll.dll"), "wine_get_version")) {
        hlog("camera: Camera=1 fora do Wine (driver real) - sem shim");
        return 0;
    }
    if (iat_hook(exe, "MF.dll", "MFEnumDeviceSources", (void *)h_MFEnumDeviceSources,
                 (void **)&o_MFEnumDeviceSources)) {
        hlog("camera: enumerador MF substituido (Wine)");
        return 1;
    }
    hlog("camera: MFEnumDeviceSources nao encontrado na IAT");
    return 0;
}
