/* Optional compiled kernels for p2d's image codecs (loaded by p2d/pdf/speedups.py).
 *
 * Every function mirrors a pure-Python one -- same integer arithmetic, same order of floating-point
 * operations (built with FP contraction off) -- so a conversion gives the same result whether or
 * not this module was built:
 *
 *   MQ            p2d/pdf/mq.py MQDecoder, plus jbig2.generic_region / jbig2.refinement_region
 *   t1_block      p2d/pdf/jpx.py _t1_block
 *   idwt_level    p2d/pdf/jpx.py _idwt_level
 *   inverse_mct   p2d/pdf/jpx.py _inverse_mct
 *   to_samples    p2d/pdf/jpx.py _to_samples
 *   jpeg_frame    p2d/pdf/jpeg.py _jpeg_frame
 *   jpeg_encode_scan  p2d/pdf/jpeg.py _jpeg_encode_scan
 *   cmyk_to_rgb   p2d/model/images.py _py_cmyk_to_rgb
 *
 * All reads are bounds-checked against the input; bad input raises ValueError. Only the stable
 * ABI (Python 3.12 limited API) is used, so one build serves every later Python version.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if defined(__clang__)
#pragma STDC FP_CONTRACT OFF
#endif
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

#define MAX_PIXELS ((int64_t)1 << 28)

static PyObject *value_error(const char *msg) {
    PyErr_SetString(PyExc_ValueError, msg);
    return NULL;
}

/* bytes or bytearray -> pointer and length (no "#" formats: their length type differs between
   the Python versions one stable-ABI build serves) */
static int get_bytes(PyObject *o, const uint8_t **p, Py_ssize_t *n) {
    if (PyBytes_Check(o)) {
        *p = (const uint8_t *)PyBytes_AsString(o);
        *n = PyBytes_Size(o);
        return 0;
    }
    if (PyByteArray_Check(o)) {
        *p = (const uint8_t *)PyByteArray_AsString(o);
        *n = PyByteArray_Size(o);
        return 0;
    }
    PyErr_SetString(PyExc_TypeError, "expected bytes or bytearray");
    return -1;
}

/* Python's floor division by 2**k for any sign */
static inline int64_t floor_shr(int64_t v, int k) {
    return v >= 0 ? v >> k : -((-v + ((int64_t)1 << k) - 1) >> k);
}

/* Python's int(v / 2) for the reversible paths: truncation toward zero */
static inline int64_t trunc_half(int64_t v) {
    return v >= 0 ? v >> 1 : -((-v) >> 1);
}

/* ------------------------------------------------------------------ MQ arithmetic decoder */

static const uint16_t QE[47] = {
    0x5601, 0x3401, 0x1801, 0x0AC1, 0x0521, 0x0221, 0x5601, 0x5401, 0x4801, 0x3801, 0x3001, 0x2401,
    0x1C01, 0x1601, 0x5601, 0x5401, 0x5101, 0x4801, 0x3801, 0x3401, 0x3001, 0x2801, 0x2401, 0x2201,
    0x1C01, 0x1801, 0x1601, 0x1401, 0x1201, 0x1101, 0x0AC1, 0x09C1, 0x08A1, 0x0521, 0x0441, 0x02A1,
    0x0221, 0x0141, 0x0111, 0x0085, 0x0049, 0x0025, 0x0015, 0x0009, 0x0005, 0x0001, 0x5601};
static const uint8_t NMPS[47] = {1,  2,  3,  4,  5,  38, 7,  8,  9,  10, 11, 12, 13, 29, 15, 16,
                                 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32,
                                 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 45, 46};
static const uint8_t NLPS[47] = {1,  6,  9,  12, 29, 33, 6,  14, 14, 14, 17, 18, 20, 21, 14, 14,
                                 15, 16, 17, 18, 19, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29,
                                 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 46};
static uint8_t AFTER_MPS[94], AFTER_LPS[94];

typedef struct {
    const uint8_t *d;
    Py_ssize_t n; /* bytes past n read as 0xFF */
    Py_ssize_t bp;
    uint64_t c;
    uint32_t a;
    int ct;
} mq_t;

static inline unsigned mq_at(const mq_t *m, Py_ssize_t i) { return i < m->n ? m->d[i] : 0xFF; }

static void mq_byte_in(mq_t *m) {
    if (mq_at(m, m->bp) == 0xFF) {
        if (mq_at(m, m->bp + 1) > 0x8F) {
            m->c += 0xFF00;
            m->ct = 8;
            return;
        }
        m->bp++;
        m->c += (uint64_t)mq_at(m, m->bp) << 9;
        m->ct = 7;
    } else {
        m->bp++;
        m->c += (uint64_t)mq_at(m, m->bp) << 8;
        m->ct = 8;
    }
}

static void mq_init(mq_t *m, const uint8_t *d, Py_ssize_t n) {
    m->d = d;
    m->n = n;
    m->bp = 0;
    m->c = (uint64_t)mq_at(m, 0) << 16;
    m->ct = 0;
    mq_byte_in(m);
    m->c <<= 7;
    m->ct -= 7;
    m->a = 0x8000;
}

/* one decision in context cx[i]; contexts only ever hold states this module wrote */
static inline int mq_decode(mq_t *m, uint8_t *cx, Py_ssize_t i) {
    unsigned st = cx[i] % 94;
    uint32_t qe = QE[st >> 1];
    uint32_t a = m->a - qe;
    uint64_t c = m->c;
    int d;
    if ((c >> 16) < qe) {
        if (a < qe) {
            d = st & 1;
            cx[i] = AFTER_MPS[st];
        } else {
            d = (st & 1) ^ 1;
            cx[i] = AFTER_LPS[st];
        }
        a = qe;
    } else {
        c -= (uint64_t)qe << 16;
        if (a & 0x8000) {
            m->a = a;
            m->c = c;
            return st & 1;
        }
        if (a < qe) {
            d = (st & 1) ^ 1;
            cx[i] = AFTER_LPS[st];
        } else {
            d = st & 1;
            cx[i] = AFTER_MPS[st];
        }
    }
    int ct = m->ct;
    do {
        if (ct == 0) {
            m->c = c;
            mq_byte_in(m);
            c = m->c;
            ct = m->ct;
        }
        a <<= 1;
        c = (c << 1) & 0xFFFFFFFFu;
        ct--;
    } while (!(a & 0x8000));
    m->a = a;
    m->c = c;
    m->ct = ct;
    return d;
}

typedef struct {
    PyObject_HEAD
    mq_t m;
    uint8_t *buf;
} MQObject;

static PyObject *MQ_new(PyTypeObject *type, PyObject *args, PyObject *kw) {
    const uint8_t *data;
    PyObject *data_o, *end_o = Py_None;
    Py_ssize_t len, start = 0;
    if (kw && PyDict_Size(kw))
        return value_error("MQ takes positional arguments only");
    if (!PyArg_ParseTuple(args, "O|nO", &data_o, &start, &end_o) || get_bytes(data_o, &data, &len) < 0)
        return NULL;
    Py_ssize_t end = len;
    if (end_o != Py_None) {
        end = PyLong_AsSsize_t(end_o);
        if (end == -1 && PyErr_Occurred())
            return NULL;
    }
    if (start < 0) start = 0;
    if (start > len) start = len;
    if (end > len) end = len;
    if (end < start) end = start;
    allocfunc alloc = (allocfunc)PyType_GetSlot(type, Py_tp_alloc);
    MQObject *self = (MQObject *)alloc(type, 0);
    if (!self)
        return NULL;
    self->buf = malloc((size_t)(end - start) + 1);
    if (!self->buf) {
        Py_DECREF(self);
        return PyErr_NoMemory();
    }
    memcpy(self->buf, data + start, (size_t)(end - start));
    mq_init(&self->m, self->buf, end - start);
    return (PyObject *)self;
}

static void MQ_dealloc(PyObject *o) {
    PyTypeObject *tp = Py_TYPE(o);
    free(((MQObject *)o)->buf);
    freefunc f = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    f(o);
    Py_DECREF(tp);
}

static uint8_t *bytearray_ptr(PyObject *o, Py_ssize_t need) {
    if (PyByteArray_Size(o) < need) {
        value_error("context array too small");
        return NULL;
    }
    return (uint8_t *)PyByteArray_AsString(o);
}

static PyObject *MQ_decode_m(MQObject *self, PyObject *args) {
    PyObject *cxo;
    Py_ssize_t i;
    if (!PyArg_ParseTuple(args, "O!n", &PyByteArray_Type, &cxo, &i))
        return NULL;
    if (i < 0)
        return value_error("negative context");
    uint8_t *cx = bytearray_ptr(cxo, i + 1);
    if (!cx)
        return NULL;
    return PyLong_FromLong(mq_decode(&self->m, cx, i));
}

/* IAx integer decoding (T.88 A.2): 0 ok, 1 out-of-band */
static int ia_integer(mq_t *m, uint8_t *cx, int64_t *out) {
    unsigned prev = 1;
#define IA_BITS(n, v)                                                                           \
    do {                                                                                        \
        v = 0;                                                                                  \
        for (int _k = 0; _k < (n); _k++) {                                                      \
            int _b = mq_decode(m, cx, prev);                                                    \
            prev = prev < 256 ? (prev << 1 | _b) : (((prev << 1 | _b) & 511) | 256);            \
            v = v << 1 | (uint64_t)_b;                                                          \
        }                                                                                       \
    } while (0)
    uint64_t sign, t, v;
    IA_BITS(1, sign);
    IA_BITS(1, t);
    if (!t) {
        IA_BITS(2, v);
    } else {
        IA_BITS(1, t);
        if (!t) {
            IA_BITS(4, v);
            v += 4;
        } else {
            IA_BITS(1, t);
            if (!t) {
                IA_BITS(6, v);
                v += 20;
            } else {
                IA_BITS(1, t);
                if (!t) {
                    IA_BITS(8, v);
                    v += 84;
                } else {
                    IA_BITS(1, t);
                    if (!t) {
                        IA_BITS(12, v);
                        v += 340;
                    } else {
                        IA_BITS(32, v);
                        v += 4436;
                    }
                }
            }
        }
    }
#undef IA_BITS
    if (sign) {
        if (!v)
            return 1;
        *out = -(int64_t)v;
    } else {
        *out = (int64_t)v;
    }
    return 0;
}

static PyObject *MQ_integer(MQObject *self, PyObject *args) {
    PyObject *cxo;
    if (!PyArg_ParseTuple(args, "O!", &PyByteArray_Type, &cxo))
        return NULL;
    uint8_t *cx = bytearray_ptr(cxo, 512);
    if (!cx)
        return NULL;
    int64_t v;
    if (ia_integer(&self->m, cx, &v))
        Py_RETURN_NONE;
    return PyLong_FromLongLong(v);
}

static PyObject *MQ_iaid(MQObject *self, PyObject *args) {
    PyObject *cxo;
    int n;
    if (!PyArg_ParseTuple(args, "O!i", &PyByteArray_Type, &cxo, &n))
        return NULL;
    if (n < 0 || n > 32)
        return value_error("bad IAID code length");
    uint8_t *cx = bytearray_ptr(cxo, (Py_ssize_t)2 << n);
    if (!cx)
        return NULL;
    uint64_t prev = 1;
    for (int k = 0; k < n; k++)
        prev = prev << 1 | (uint64_t)mq_decode(&self->m, cx, (Py_ssize_t)prev);
    return PyLong_FromUnsignedLongLong(prev - ((uint64_t)1 << n));
}

/* a sequence of ints into out[0..n), or defaults when the sequence is empty */
static int read_ints(PyObject *seq, int *out, int n, const int *defaults) {
    Py_ssize_t len = PySequence_Size(seq);
    if (len < 0)
        return -1;
    if (len == 0) {
        memcpy(out, defaults, sizeof(int) * (size_t)n);
        return 0;
    }
    if (len < n) {
        value_error("too few AT pixels");
        return -1;
    }
    for (int i = 0; i < n; i++) {
        PyObject *it = PySequence_GetItem(seq, i);
        if (!it)
            return -1;
        long v = PyLong_AsLong(it);
        Py_DECREF(it);
        if (v == -1 && PyErr_Occurred())
            return -1;
        out[i] = (int)v;
    }
    return 0;
}

static PyObject *pack_bits(const uint8_t *img, Py_ssize_t w, Py_ssize_t h) {
    Py_ssize_t stride = (w + 7) / 8;
    PyObject *out = PyBytes_FromStringAndSize(NULL, stride * h);
    if (!out)
        return NULL;
    uint8_t *o = (uint8_t *)PyBytes_AsString(out);
    memset(o, 0, (size_t)(stride * h));
    for (Py_ssize_t y = 0; y < h; y++)
        for (Py_ssize_t x = 0; x < w; x++)
            if (img[y * w + x])
                o[y * stride + x / 8] |= (uint8_t)(0x80 >> (x % 8));
    return out;
}

static const int TPGD_CX[4] = {0x9B25, 0x0795, 0x00E5, 0x0195};

/* jbig2.generic_region: arithmetic generic region decoding -> packed rows */
static PyObject *MQ_generic(MQObject *self, PyObject *args) {
    Py_ssize_t w, h;
    int tmpl, tpgdon;
    PyObject *at_o, *cxo;
    if (!PyArg_ParseTuple(args, "nniOiO!", &w, &h, &tmpl, &at_o, &tpgdon, &PyByteArray_Type, &cxo))
        return NULL;
    if (w < 0 || h < 0 || tmpl < 0 || tmpl > 3 || (w && h > MAX_PIXELS / w))
        return value_error("bad JBIG2 generic region");
    static const int def0[8] = {3, -1, -3, -1, 2, -2, -2, -2}, def1[2] = {3, -1}, def2[2] = {2, -1};
    int at[8];
    if (read_ints(at_o, at, tmpl == 0 ? 8 : 2, tmpl == 0 ? def0 : tmpl == 1 ? def1 : def2) < 0)
        return NULL;
    /* context bits from the highest down (T.88 6.2.5.3); AT pixels at their fixed places */
    int dx[16], dy[16], nb = 0;
#define P(a, b) (dx[nb] = (a), dy[nb] = (b), nb++)
    if (tmpl == 0) {
        P(at[6], at[7]); P(-1, -2); P(0, -2); P(1, -2); P(at[4], at[5]); P(at[2], at[3]);
        P(-2, -1); P(-1, -1); P(0, -1); P(1, -1); P(2, -1); P(at[0], at[1]);
        P(-4, 0); P(-3, 0); P(-2, 0); P(-1, 0);
    } else if (tmpl == 1) {
        P(-1, -2); P(0, -2); P(1, -2); P(2, -2); P(-2, -1); P(-1, -1); P(0, -1); P(1, -1); P(2, -1);
        P(at[0], at[1]); P(-3, 0); P(-2, 0); P(-1, 0);
    } else if (tmpl == 2) {
        P(-1, -2); P(0, -2); P(1, -2); P(-2, -1); P(-1, -1); P(0, -1); P(1, -1); P(at[0], at[1]);
        P(-2, 0); P(-1, 0);
    } else {
        P(-3, -1); P(-2, -1); P(-1, -1); P(0, -1); P(1, -1); P(at[0], at[1]);
        P(-4, 0); P(-3, 0); P(-2, 0); P(-1, 0);
    }
#undef P
    for (int k = 0; k < nb; k++)
        if (dy[k] > 0)
            return value_error("JBIG2 AT pixel below the current row");
    uint8_t *cx = bytearray_ptr(cxo, (Py_ssize_t)1 << 16);
    if (!cx)
        return NULL;
    uint8_t *img = calloc((size_t)(w * h) + 1, 1);
    if (!img)
        return PyErr_NoMemory();
    int ltp = 0;
    for (Py_ssize_t y = 0; y < h; y++) {
        uint8_t *row = img + y * w;
        if (tpgdon) {
            ltp ^= mq_decode(&self->m, cx, TPGD_CX[tmpl]);
            if (ltp) {
                if (y)
                    memcpy(row, row - w, (size_t)w);
                continue;
            }
        }
        for (Py_ssize_t x = 0; x < w; x++) {
            unsigned ctx = 0;
            for (int k = 0; k < nb; k++) {
                Py_ssize_t xx = x + dx[k], yy = y + dy[k];
                ctx = ctx << 1 | (yy >= 0 && xx >= 0 && xx < w ? img[yy * w + xx] : 0);
            }
            row[x] = (uint8_t)mq_decode(&self->m, cx, ctx);
        }
    }
    PyObject *out = pack_bits(img, w, h);
    free(img);
    return out;
}

/* jbig2.refinement_region: generic refinement decoding against a packed reference -> packed rows */
static PyObject *MQ_refine(MQObject *self, PyObject *args) {
    Py_ssize_t w, h, rlen, rw, rh, rdx, rdy;
    int tmpl, tpgron;
    const uint8_t *ref;
    PyObject *ref_o, *at_o, *cxo;
    if (!PyArg_ParseTuple(args, "nniOnnnnOiO!", &w, &h, &tmpl, &ref_o, &rw, &rh, &rdx, &rdy, &at_o, &tpgron,
                          &PyByteArray_Type, &cxo) ||
        get_bytes(ref_o, &ref, &rlen) < 0)
        return NULL;
    if (w < 0 || h < 0 || rw < 0 || rh < 0 || tmpl < 0 || tmpl > 1 || (w && h > MAX_PIXELS / w))
        return value_error("bad JBIG2 refinement region");
    Py_ssize_t rstride = (rw + 7) / 8;
    if (rlen < rstride * rh)
        return value_error("JBIG2 reference bitmap too short");
    static const int def[4] = {-1, -1, -1, -1};
    int at[4];
    if (read_ints(at_o, at, 4, def) < 0)
        return NULL;
    if (tmpl == 0 && at[1] > 0)
        return value_error("JBIG2 AT pixel below the current row");
    uint8_t *cx = bytearray_ptr(cxo, (Py_ssize_t)1 << 13);
    if (!cx)
        return NULL;
    uint8_t *img = calloc((size_t)(w * h) + 1, 1);
    if (!img)
        return PyErr_NoMemory();
#define CUR(xx, yy) ((yy) >= 0 && (xx) >= 0 && (xx) < w ? img[(yy) * w + (xx)] : 0)
#define REF(xx, yy) (((xx) - rdx) >= 0 && ((xx) - rdx) < rw && ((yy) - rdy) >= 0 && ((yy) - rdy) < rh \
                         ? (ref[((yy) - rdy) * rstride + ((xx) - rdx) / 8] >> (7 - ((xx) - rdx) % 8)) & 1 : 0)
    int ltp = 0;
    for (Py_ssize_t y = 0; y < h; y++) {
        if (tpgron)
            ltp ^= mq_decode(&self->m, cx, tmpl ? 0x80 : 0x100);
        for (Py_ssize_t x = 0; x < w; x++) {
            if (ltp) {
                int s = REF(x - 1, y - 1) + REF(x, y - 1) + REF(x + 1, y - 1) + REF(x - 1, y) + REF(x, y) +
                        REF(x + 1, y) + REF(x - 1, y + 1) + REF(x, y + 1) + REF(x + 1, y + 1);
                if (s == 0 || s == 9) {
                    img[y * w + x] = s ? 1 : 0;
                    continue;
                }
            }
            unsigned ctx;
            if (tmpl == 0)
                ctx = CUR(x - 1, y) | CUR(x + 1, y - 1) << 1 | CUR(x, y - 1) << 2 | CUR(x + at[0], y + at[1]) << 3 |
                      REF(x + 1, y + 1) << 4 | REF(x, y + 1) << 5 | REF(x - 1, y + 1) << 6 | REF(x + 1, y) << 7 |
                      REF(x, y) << 8 | REF(x - 1, y) << 9 | REF(x + 1, y - 1) << 10 | REF(x, y - 1) << 11 |
                      REF(x + at[2], y + at[3]) << 12;
            else
                ctx = CUR(x - 1, y) | CUR(x + 1, y - 1) << 1 | CUR(x, y - 1) << 2 | CUR(x - 1, y - 1) << 3 |
                      REF(x + 1, y + 1) << 4 | REF(x, y + 1) << 5 | REF(x + 1, y) << 6 | REF(x, y) << 7 |
                      REF(x - 1, y) << 8 | REF(x, y - 1) << 9;
            img[y * w + x] = (uint8_t)mq_decode(&self->m, cx, ctx);
        }
    }
#undef CUR
#undef REF
    PyObject *out = pack_bits(img, w, h);
    free(img);
    return out;
}

static PyMethodDef MQ_methods[] = {
    {"decode", (PyCFunction)MQ_decode_m, METH_VARARGS, "decode(cx, i) -> one decision in context cx[i]"},
    {"integer", (PyCFunction)MQ_integer, METH_VARARGS, "integer(cx) -> IAx value, or None out-of-band"},
    {"iaid", (PyCFunction)MQ_iaid, METH_VARARGS, "iaid(cx, n) -> n-bit symbol ID"},
    {"generic", (PyCFunction)MQ_generic, METH_VARARGS, "generic(w, h, template, at, tpgdon, cx) -> packed rows"},
    {"refine", (PyCFunction)MQ_refine, METH_VARARGS,
     "refine(w, h, template, ref, rw, rh, dx, dy, at, tpgron, cx) -> packed rows"},
    {NULL, NULL, 0, NULL}};

static PyType_Slot MQ_slots[] = {{Py_tp_new, MQ_new},
                                 {Py_tp_dealloc, MQ_dealloc},
                                 {Py_tp_methods, MQ_methods},
                                 {Py_tp_doc, "MQ(data, start=0, end=None): MQ arithmetic decoder"},
                                 {0, NULL}};
static PyType_Spec MQ_spec = {"p2d._speedups.MQ", sizeof(MQObject), 0, Py_TPFLAGS_DEFAULT, MQ_slots};

/* ------------------------------------------------------------------ JPEG 2000 tier 1 */

static uint8_t ZC[4][256], SC[256];

static void build_t1_tables(void) {
    for (int o = 0; o < 4; o++)
        for (int n = 0; n < 256; n++) {
            int h = (n & 1) + (n >> 1 & 1), v = (n >> 2 & 1) + (n >> 3 & 1), d = 0;
            for (int k = 4; k < 8; k++)
                d += n >> k & 1;
            if (o == 1) {
                int t = h;
                h = v;
                v = t;
            }
            int c;
            if (o == 3) {
                int hv = h + v;
                if (d >= 3) c = 8;
                else if (d == 2) c = hv ? 7 : 6;
                else if (d == 1) c = hv >= 2 ? 5 : hv ? 4 : 3;
                else c = hv >= 2 ? 2 : hv;
            } else if (h == 2) c = 8;
            else if (h == 1) c = v ? 7 : d ? 6 : 5;
            else c = v == 2 ? 4 : v ? 3 : d >= 2 ? 2 : d;
            ZC[o][n] = (uint8_t)c;
        }
    for (int n = 0; n < 256; n++) {
        int hc = 0, vc = 0;
        for (int k = 0; k < 2; k++)
            if (n >> k & 1)
                hc += (n >> (4 + k) & 1) ? -1 : 1;
        for (int k = 2; k < 4; k++)
            if (n >> k & 1)
                vc += (n >> (4 + k) & 1) ? -1 : 1;
        hc = hc > 1 ? 1 : hc < -1 ? -1 : hc;
        vc = vc > 1 ? 1 : vc < -1 ? -1 : vc;
        int ctx, x;
        if (hc == 1) { ctx = vc == 1 ? 13 : vc == 0 ? 12 : 11; x = 0; }
        else if (hc == 0) { ctx = vc == 0 ? 9 : 10; x = vc == -1; }
        else { ctx = vc == 1 ? 11 : vc == 0 ? 12 : 13; x = 1; }
        SC[n] = (uint8_t)(ctx << 1 | x);
    }
}

typedef struct {
    const uint8_t *d;
    Py_ssize_t n, pos;
    unsigned c;
    int ct;
} raw_t;

static int raw_decode(raw_t *r) {
    if (r->ct == 0) {
        unsigned b = r->pos < r->n ? r->d[r->pos] : 0xFF;
        if (r->c == 0xFF) {
            if (b > 0x8F) {
                r->c = 0xFF;
                r->ct = 8;
            } else {
                r->c = b;
                r->ct = 7;
                r->pos++;
            }
        } else {
            r->c = b;
            r->ct = 8;
            r->pos++;
        }
    }
    r->ct--;
    return r->c >> r->ct & 1;
}

typedef struct {
    int raw;
    mq_t mq;
    raw_t rw;
    uint8_t *cx;
} t1dec_t;

static inline int t1d(t1dec_t *t, int ctx) { return t->raw ? raw_decode(&t->rw) : mq_decode(&t->mq, t->cx, ctx); }

static void t1_reset_cx(uint8_t *cx) {
    memset(cx, 0, 19);
    cx[0] = 4 << 1;
    cx[17] = 3 << 1;
    cx[18] = 46 << 1;
}

/* jpx._t1_block: EBCOT decoding of one code-block, ROI and dequantisation */
static PyObject *t1_block(PyObject *mod, PyObject *args) {
    const uint8_t *data;
    Py_ssize_t dlen, w, h;
    PyObject *data_o, *segs_o;
    int orient, numbps, style, roi, rev;
    double scale;
    if (!PyArg_ParseTuple(args, "OOnniiiipd", &data_o, &segs_o, &w, &h, &orient, &numbps, &style, &roi, &rev,
                          &scale) ||
        get_bytes(data_o, &data, &dlen) < 0)
        return NULL;
    if (w < 0 || h < 0 || w * h > ((Py_ssize_t)1 << 20) || orient < 0 || orient > 3 || roi < 0 || roi > 37)
        return value_error("bad JPEG 2000 code-block");
    Py_ssize_t n = w * h;
    PyObject *out = PyList_New(n);
    if (!out)
        return NULL;
    if (numbps <= 0 || numbps > 30 || !w || !h) {
        for (Py_ssize_t i = 0; i < n; i++)
            PyList_SetItem(out, i, rev ? PyLong_FromLong(0) : PyFloat_FromDouble(0.0));
        return out;
    }
    Py_ssize_t nsegs = PySequence_Size(segs_o);
    if (nsegs < 0) {
        Py_DECREF(out);
        return NULL;
    }
    Py_ssize_t stride = w + 2, size = stride * (h + 2);
    uint8_t *mem = calloc((size_t)size, 7);
    int64_t *mag = calloc((size_t)size, sizeof(int64_t));
    Py_ssize_t *seglen = malloc(sizeof(Py_ssize_t) * (size_t)(nsegs + 1));
    long *segpasses = malloc(sizeof(long) * (size_t)(nsegs + 1));
    if (!mem || !mag || !seglen || !segpasses) {
        free(mem); free(mag); free(seglen); free(segpasses);
        Py_DECREF(out);
        return PyErr_NoMemory();
    }
    uint8_t *sig = mem, *seen = mem + size, *refined = mem + 2 * size, *nbm = mem + 3 * size, *sg = mem + 4 * size,
            *neg = mem + 5 * size, *top = mem + 6 * size;
    long total = 0;
    for (Py_ssize_t s = 0; s < nsegs; s++) {
        PyObject *it = PySequence_GetItem(segs_o, s);
        if (!it) goto fail;
        PyObject *a = PySequence_GetItem(it, 0), *b = PySequence_GetItem(it, 1);
        Py_DECREF(it);
        if (!a || !b) { Py_XDECREF(a); Py_XDECREF(b); goto fail; }
        seglen[s] = PyLong_AsSsize_t(a);
        segpasses[s] = PyLong_AsLong(b);
        Py_DECREF(a);
        Py_DECREF(b);
        if (PyErr_Occurred()) goto fail;
        total += segpasses[s];
    }
    if (style & 8)
        for (Py_ssize_t y0 = 0; y0 < h; y0 += 4)
            for (Py_ssize_t x = 0; x < w; x++)
                top[(y0 + 1) * stride + x + 1] = 1;
    const uint8_t *zc = ZC[orient];
    uint8_t cx[19];
    t1_reset_cx(cx);
    t1dec_t dec;
    dec.cx = cx;
    long k = 0;
    Py_ssize_t pos = 0;

#define SIGNIFICANT(i, s)                                                         \
    do {                                                                          \
        Py_ssize_t _i = (i);                                                      \
        int _s = (s);                                                             \
        sig[_i] = 1;                                                              \
        neg[_i] = (uint8_t)_s;                                                    \
        nbm[_i - 1] |= 2; sg[_i - 1] |= (uint8_t)(_s << 1);                       \
        nbm[_i + 1] |= 1; sg[_i + 1] |= (uint8_t)_s;                              \
        nbm[_i + stride] |= 4; sg[_i + stride] |= (uint8_t)(_s << 2);             \
        nbm[_i + stride - 1] |= 32; nbm[_i + stride + 1] |= 16;                   \
        if (!top[_i]) {                                                           \
            nbm[_i - stride] |= 8; sg[_i - stride] |= (uint8_t)(_s << 3);         \
            nbm[_i - stride - 1] |= 128; nbm[_i - stride + 1] |= 64;              \
        }                                                                         \
    } while (0)
#define SIGN_OF(i) (v_ = SC[(nbm[i] & 15) | sg[i] << 4], t1d(&dec, v_ >> 1) ^ (v_ & 1))

    for (Py_ssize_t s = 0; s < nsegs; s++) {
        int active = 0;
        Py_ssize_t a0 = pos < dlen ? pos : dlen, len = seglen[s] < 0 ? 0 : seglen[s];
        Py_ssize_t a1 = len > dlen - a0 ? dlen : a0 + len;
        for (long p = 0; p < segpasses[s]; p++) {
            if (k >= total || k >= 3L * numbps - 2)
                break;
            int kind = (int)((k + 2) % 3);
            int bp = numbps - 1 - (int)((k + 2) / 3);
            int raw = (style & 1) && k >= 10 && kind != 2;
            if (!active) {
                dec.raw = raw;
                if (raw) {
                    dec.rw.d = data + a0;
                    dec.rw.n = a1 - a0;
                    dec.rw.pos = 0;
                    dec.rw.c = 0;
                    dec.rw.ct = 0;
                } else {
                    mq_init(&dec.mq, data + a0, a1 - a0);
                }
                active = 1;
            }
            int64_t one = (int64_t)3 << bp, half = (int64_t)1 << bp;
            unsigned v_;
            for (Py_ssize_t y0 = 0; y0 < h; y0 += 4) {
                Py_ssize_t y1 = y0 + 4 < h ? y0 + 4 : h;
                for (Py_ssize_t x = 0; x < w; x++) {
                    Py_ssize_t first = (y0 + 1) * stride + x + 1;
                    if (kind == 0) {
                        for (Py_ssize_t y = y0; y < y1; y++) {
                            Py_ssize_t i = first + (y - y0) * stride;
                            if (sig[i] || !nbm[i])
                                continue;
                            seen[i] = 1;
                            if (t1d(&dec, zc[nbm[i]])) {
                                int sgn = raw ? t1d(&dec, 0) : (int)SIGN_OF(i);
                                SIGNIFICANT(i, sgn);
                                mag[i] = one;
                            }
                        }
                    } else if (kind == 1) {
                        for (Py_ssize_t y = y0; y < y1; y++) {
                            Py_ssize_t i = first + (y - y0) * stride;
                            if (sig[i] && !seen[i]) {
                                int b = t1d(&dec, refined[i] ? 16 : nbm[i] ? 15 : 14);
                                mag[i] += b ? half : -half;
                                refined[i] = 1;
                            }
                        }
                    } else {
                        Py_ssize_t j = 0;
                        if (y1 - y0 == 4) {
                            Py_ssize_t a = first, b = a + stride, c = b + stride, d = c + stride;
                            if (!(sig[a] | sig[b] | sig[c] | sig[d] | seen[a] | seen[b] | seen[c] | seen[d] | nbm[a] |
                                  nbm[b] | nbm[c] | nbm[d])) {
                                if (!t1d(&dec, 17))
                                    continue;
                                j = t1d(&dec, 18) << 1;
                                j |= t1d(&dec, 18);
                                Py_ssize_t i = first + j * stride;
                                int sgn = (int)SIGN_OF(i);
                                SIGNIFICANT(i, sgn);
                                mag[i] = one;
                                j++;
                            }
                        }
                        for (Py_ssize_t y = y0 + j; y < y1; y++) {
                            Py_ssize_t i = first + (y - y0) * stride;
                            if (sig[i] || seen[i])
                                continue;
                            if (t1d(&dec, zc[nbm[i]])) {
                                int sgn = (int)SIGN_OF(i);
                                SIGNIFICANT(i, sgn);
                                mag[i] = one;
                            }
                        }
                    }
                }
            }
            if (kind == 2) {
                memset(seen, 0, (size_t)size);
                if (style & 32)
                    for (int q = 0; q < 4; q++)
                        t1d(&dec, 18);
            }
            if (style & 2)
                t1_reset_cx(cx);
            k++;
        }
        pos += seglen[s];
    }
#undef SIGNIFICANT
#undef SIGN_OF
    int64_t lim = (int64_t)2 << roi;
    for (Py_ssize_t y = 0; y < h; y++)
        for (Py_ssize_t x = 0; x < w; x++) {
            Py_ssize_t i = (y + 1) * stride + x + 1;
            int64_t v = neg[i] ? -mag[i] : mag[i];
            if (roi && !(-lim < v && v < lim))
                v = v > 0 ? v >> roi : -((-v) >> roi);
            PyObject *o = rev ? PyLong_FromLongLong(trunc_half(v)) : PyFloat_FromDouble((double)v * scale);
            if (!o) goto fail;
            PyList_SetItem(out, y * w + x, o);
        }
    free(mem); free(mag); free(seglen); free(segpasses);
    return out;
fail:
    free(mem); free(mag); free(seglen); free(segpasses);
    Py_DECREF(out);
    return NULL;
}

/* ------------------------------------------------------------------ JPEG 2000 wavelet and colour */

static Py_ssize_t mirror_index(Py_ssize_t k, Py_ssize_t n) {
    if (n == 1)
        return 0;
    Py_ssize_t period = 2 * (n - 1), m = k % period;
    if (m < 0)
        m += period;
    return m < n ? m : period - m;
}

/* one 1-D synthesis of n samples starting at absolute index i0; e is scratch of n + 8 */
static void sr53(int64_t *x, Py_ssize_t n, Py_ssize_t i0, int64_t *e) {
    if (n == 1) {
        if (i0 & 1)
            x[0] = trunc_half(x[0]);
        return;
    }
    for (Py_ssize_t j = 0; j < n + 4; j++)
        e[j] = x[mirror_index(j - 2, n)];
    int off = (int)(i0 & 1);
    for (Py_ssize_t j = off == 0 ? 2 : 1; j <= n + 2; j += 2)
        e[j] = e[j] - floor_shr(e[j - 1] + e[j + 1] + 2, 2);
    for (Py_ssize_t j = off == 0 ? 3 : 2; j <= n + 1; j += 2)
        e[j] = e[j] + floor_shr(e[j - 1] + e[j + 1], 1);
    memcpy(x, e + 2, sizeof(int64_t) * (size_t)n);
}

static const double A97 = -1.586134342059924, B97 = -0.052980118572961, G97 = 0.882911075530934,
                    D97 = 0.443506852043971, K97 = 1.230174104914001;

static void sr97(double *x, Py_ssize_t n, Py_ssize_t i0, double *e) {
    if (n == 1) {
        if (i0 & 1)
            x[0] = x[0] / 2;
        return;
    }
    Py_ssize_t L = n + 8;
    for (Py_ssize_t j = 0; j < L; j++)
        e[j] = x[mirror_index(j - 4, n)];
    int ev = (int)(i0 & 1), od = 1 - ev;
    for (Py_ssize_t j = ev; j < L; j += 2)
        e[j] = e[j] * K97;
    for (Py_ssize_t j = od; j < L; j += 2)
        e[j] = e[j] / K97;
    const int firsts[4] = {ev, od, ev, od};
    const double coefs[4] = {D97, G97, B97, A97};
    for (int st = 0; st < 4; st++) {
        Py_ssize_t s = firsts[st] >= 1 ? firsts[st] : firsts[st] + 2;
        double c = coefs[st];
        for (Py_ssize_t j = s; j <= L - 2; j += 2)
            e[j] = e[j] - c * (e[j - 1] + e[j + 1]);
    }
    memcpy(x, e + 4, sizeof(double) * (size_t)n);
}

static int seq_to_i64(PyObject *seq, int64_t *out, Py_ssize_t n) {
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *it = PySequence_GetItem(seq, i);
        if (!it)
            return -1;
        out[i] = PyLong_AsLongLong(it);
        Py_DECREF(it);
        if (out[i] == -1 && PyErr_Occurred())
            return -1;
    }
    return 0;
}

static int seq_to_f64(PyObject *seq, double *out, Py_ssize_t n) {
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *it = PySequence_GetItem(seq, i);
        if (!it)
            return -1;
        out[i] = PyFloat_AsDouble(it);
        Py_DECREF(it);
        if (out[i] == -1.0 && PyErr_Occurred())
            return -1;
    }
    return 0;
}

static PyObject *list_from(const void *vals, Py_ssize_t n, int ints) {
    PyObject *out = PyList_New(n);
    if (!out)
        return NULL;
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *o = ints ? PyLong_FromLongLong(((const int64_t *)vals)[i])
                           : PyFloat_FromDouble(((const double *)vals)[i]);
        if (!o) {
            Py_DECREF(out);
            return NULL;
        }
        PyList_SetItem(out, i, o);
    }
    return out;
}

/* jpx._idwt_level: interleave four bands of resolution [u0, u1) x [v0, v1), filter rows then columns */
static PyObject *idwt_level(PyObject *mod, PyObject *args) {
    PyObject *band[4];
    Py_ssize_t u0, v0, u1, v1;
    int rev;
    if (!PyArg_ParseTuple(args, "OOOOnnnnp", &band[0], &band[1], &band[2], &band[3], &u0, &v0, &u1, &v1, &rev))
        return NULL;
    Py_ssize_t w = u1 - u0, h = v1 - v0;
    if (w <= 0 || h <= 0)
        return PyList_New(0);
    if (u0 < 0 || v0 < 0 || h > MAX_PIXELS / w)
        return value_error("bad JPEG 2000 resolution");
    Py_ssize_t lw = (u1 + 1) / 2 - (u0 + 1) / 2, hw = u1 / 2 - u0 / 2;
    Py_ssize_t ne = (v1 + 1) / 2 - (v0 + 1) / 2, no = v1 / 2 - v0 / 2; /* even / odd rows */
    Py_ssize_t need[4] = {ne * lw, ne * hw, no * lw, no * hw}, have[4];
    for (int b = 0; b < 4; b++) {
        have[b] = PySequence_Size(band[b]);
        if (have[b] < 0)
            return NULL;
        if (have[b] < need[b])
            return value_error("JPEG 2000 band too small");
    }
    size_t es = rev ? sizeof(int64_t) : sizeof(double);
    Py_ssize_t big = w > h ? w : h;
    char *img = malloc(es * (size_t)(w * h)), *bufs = malloc(es * (size_t)(need[0] + need[1] + need[2] + need[3] + 1));
    char *line = malloc(es * (size_t)(big + 8)), *scratch = malloc(es * (size_t)(big + 8));
    if (!img || !bufs || !line || !scratch) {
        free(img); free(bufs); free(line); free(scratch);
        return PyErr_NoMemory();
    }
    char *bp[4];
    Py_ssize_t o = 0;
    for (int b = 0; b < 4; b++) {
        bp[b] = bufs + es * (size_t)o;
        int r = rev ? seq_to_i64(band[b], (int64_t *)bp[b], need[b]) : seq_to_f64(band[b], (double *)bp[b], need[b]);
        if (r < 0) {
            free(img); free(bufs); free(line); free(scratch);
            return NULL;
        }
        o += need[b];
    }
    int eu = (int)(u0 & 1);
    Py_ssize_t li = 0, hi = 0;
    for (Py_ssize_t y = 0; y < h; y++) {
        int odd_row = (int)((v0 + y) & 1);
        char *lo_src = bp[odd_row ? 2 : 0] + es * (size_t)((odd_row ? hi : li) * lw);
        char *hi_src = bp[odd_row ? 3 : 1] + es * (size_t)((odd_row ? hi : li) * hw);
        if (odd_row) hi++; else li++;
        char *row = img + es * (size_t)(y * w);
        for (Py_ssize_t x = eu, k = 0; x < w; x += 2, k++)
            memcpy(row + es * (size_t)x, lo_src + es * (size_t)k, es);
        for (Py_ssize_t x = 1 - eu, k = 0; x < w; x += 2, k++)
            memcpy(row + es * (size_t)x, hi_src + es * (size_t)k, es);
        if (rev)
            sr53((int64_t *)row, w, u0, (int64_t *)scratch);
        else
            sr97((double *)row, w, u0, (double *)scratch);
    }
    for (Py_ssize_t x = 0; x < w; x++) {
        for (Py_ssize_t y = 0; y < h; y++)
            memcpy(line + es * (size_t)y, img + es * (size_t)(y * w + x), es);
        if (rev)
            sr53((int64_t *)line, h, v0, (int64_t *)scratch);
        else
            sr97((double *)line, h, v0, (double *)scratch);
        for (Py_ssize_t y = 0; y < h; y++)
            memcpy(img + es * (size_t)(y * w + x), line + es * (size_t)y, es);
    }
    PyObject *out = list_from(img, w * h, rev);
    free(img); free(bufs); free(line); free(scratch);
    return out;
}

/* jpx._inverse_mct: RCT or ICT of three planes */
static PyObject *inverse_mct(PyObject *mod, PyObject *args) {
    PyObject *p[3];
    int rev;
    if (!PyArg_ParseTuple(args, "OOOp", &p[0], &p[1], &p[2], &rev))
        return NULL;
    Py_ssize_t n = PY_SSIZE_T_MAX;
    for (int i = 0; i < 3; i++) {
        Py_ssize_t s = PySequence_Size(p[i]);
        if (s < 0)
            return NULL;
        if (s < n)
            n = s;
    }
    if (n > MAX_PIXELS)
        return value_error("JPEG 2000 plane too large");
    PyObject *res = NULL;
    if (rev) {
        int64_t *v = malloc(sizeof(int64_t) * (size_t)(3 * n + 1));
        if (!v)
            return PyErr_NoMemory();
        if (seq_to_i64(p[0], v, n) == 0 && seq_to_i64(p[1], v + n, n) == 0 && seq_to_i64(p[2], v + 2 * n, n) == 0) {
            for (Py_ssize_t i = 0; i < n; i++) {
                int64_t a = v[i], b = v[n + i], c = v[2 * n + i];
                int64_t g = a - floor_shr(b + c, 2);
                v[i] = c + g;
                v[n + i] = g;
                v[2 * n + i] = b + g;
            }
            PyObject *r = list_from(v, n, 1), *g = list_from(v + n, n, 1), *b = list_from(v + 2 * n, n, 1);
            if (r && g && b)
                res = PyTuple_Pack(3, r, g, b);
            Py_XDECREF(r); Py_XDECREF(g); Py_XDECREF(b);
        }
        free(v);
    } else {
        double *v = malloc(sizeof(double) * (size_t)(3 * n + 1));
        if (!v)
            return PyErr_NoMemory();
        if (seq_to_f64(p[0], v, n) == 0 && seq_to_f64(p[1], v + n, n) == 0 && seq_to_f64(p[2], v + 2 * n, n) == 0) {
            for (Py_ssize_t i = 0; i < n; i++) {
                double a = v[i], b = v[n + i], c = v[2 * n + i];
                v[i] = a + 1.402 * c;
                v[n + i] = a - 0.344136 * b - 0.714136 * c;
                v[2 * n + i] = a + 1.772 * b;
            }
            PyObject *r = list_from(v, n, 0), *g = list_from(v + n, n, 0), *b = list_from(v + 2 * n, n, 0);
            if (r && g && b)
                res = PyTuple_Pack(3, r, g, b);
            Py_XDECREF(r); Py_XDECREF(g); Py_XDECREF(b);
        }
        free(v);
    }
    return res;
}

/* jpx._to_samples: DC level shift, rounding and clipping -> bytes (deeper than 8 bits scaled to 8) */
static PyObject *to_samples(PyObject *mod, PyObject *args) {
    PyObject *vals;
    int depth, sgn, rev;
    if (!PyArg_ParseTuple(args, "Oipp", &vals, &depth, &sgn, &rev))
        return NULL;
    if (depth < 1 || depth > 38)
        return value_error("bad JPEG 2000 bit depth");
    Py_ssize_t n = PySequence_Size(vals);
    if (n < 0)
        return NULL;
    PyObject *out = PyBytes_FromStringAndSize(NULL, n);
    if (!out)
        return NULL;
    uint8_t *o = (uint8_t *)PyBytes_AsString(out);
    int64_t top = ((int64_t)1 << depth) - 1, shift = sgn ? 0 : (int64_t)1 << (depth - 1);
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *it = PySequence_GetItem(vals, i);
        if (!it) {
            Py_DECREF(out);
            return NULL;
        }
        int64_t s;
        if (rev) {
            s = PyLong_AsLongLong(it) + shift;
        } else {
            double f = floor(PyFloat_AsDouble(it) + (double)shift + 0.5);
            if (!isfinite(f) || f > 9.2e18 || f < -9.2e18) {
                Py_DECREF(it);
                Py_DECREF(out);
                return value_error("JPEG 2000 sample out of range");
            }
            s = (int64_t)f;
        }
        Py_DECREF(it);
        if (PyErr_Occurred()) {
            Py_DECREF(out);
            return NULL;
        }
        s = s < 0 ? 0 : s > top ? top : s;
        if (depth > 8)
            s = (s * 255 + top / 2) / top;
        o[i] = (uint8_t)s;
    }
    return out;
}

/* ------------------------------------------------------------------ JPEG frames */

static const uint8_t ZIGZAG[64] = {0,  1,  8,  16, 9,  2,  3,  10, 17, 24, 32, 25, 18, 11, 4,  5,
                                   12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6,  7,  14, 21, 28,
                                   35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
                                   58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63};
static double COS8[8][8];

typedef struct {
    uint8_t len[65536]; /* 0: no code */
    uint8_t val[65536];
} huff_t;

/* (16 counts, values) -> lookup table; mirrors jpeg._Huffman */
static huff_t *build_huffman(PyObject *table) {
    if (table == Py_None)
        return (huff_t *)value_error("JPEG scan uses an undefined Huffman table");
    PyObject *counts = PySequence_GetItem(table, 0), *values = PySequence_GetItem(table, 1);
    huff_t *t = NULL;
    if (!counts || !values)
        goto done;
    if (!PyBytes_Check(values)) {
        value_error("bad JPEG Huffman table");
        goto done;
    }
    const uint8_t *vals = (const uint8_t *)PyBytes_AsString(values);
    Py_ssize_t nv = PyBytes_Size(values);
    int cnt[16];
    if (PySequence_Size(counts) < 16) {
        value_error("bad JPEG Huffman table");
        goto done;
    }
    for (int i = 0; i < 16; i++) {
        PyObject *it = PySequence_GetItem(counts, i);
        if (!it) goto done;
        cnt[i] = (int)PyLong_AsLong(it);
        Py_DECREF(it);
        if (PyErr_Occurred()) goto done;
    }
    t = calloc(1, sizeof(huff_t));
    if (!t) {
        PyErr_NoMemory();
        goto done;
    }
    uint32_t code = 0;
    Py_ssize_t k = 0;
    for (int length = 1; length <= 16; length++) {
        for (int c = 0; c < cnt[length - 1]; c++) {
            if (k >= nv || code >= ((uint32_t)1 << length)) {
                free(t);
                t = NULL;
                value_error("bad JPEG Huffman table");
                goto done;
            }
            uint32_t span = (uint32_t)1 << (16 - length);
            memset(t->len + code * span, length, span);
            memset(t->val + code * span, vals[k], span);
            code++;
            k++;
        }
        code <<= 1;
    }
done:
    Py_XDECREF(counts);
    Py_XDECREF(values);
    return t;
}

typedef struct {
    const uint8_t *d;
    int64_t n, pos, end;
    int err;
} jbits_t;

static inline uint32_t jb_at(const jbits_t *b, int64_t i) { return i < b->n ? b->d[i] : 0; }

static int jb_huff(jbits_t *b, const huff_t *t) {
    int64_t p = b->pos, q = p >> 3;
    uint32_t v = (jb_at(b, q) << 16 | jb_at(b, q + 1) << 8 | jb_at(b, q + 2)) >> (8 - (p & 7)) & 0xFFFF;
    if (!t->len[v] || p >= b->end) {
        b->err = 1;
        return 0;
    }
    b->pos = p + t->len[v];
    return t->val[v];
}

static int64_t jb_bits(jbits_t *b, int n) {
    if (!n)
        return 0;
    int64_t p = b->pos, q = p >> 3;
    b->pos = p + n;
    int shift = 32 - (int)(p & 7) - n;
    if (shift < 0) {
        b->err = 1;
        return 0;
    }
    uint64_t v = (uint64_t)(jb_at(b, q) << 24 | jb_at(b, q + 1) << 16 | jb_at(b, q + 2) << 8 | jb_at(b, q + 3));
    return (int64_t)((v >> shift) & (((uint64_t)1 << n) - 1));
}

static inline int64_t jb_extend(jbits_t *b, int s) {
    int64_t v = jb_bits(b, s);
    if (b->err)
        return 0;
    return v < ((int64_t)1 << (s - 1)) ? v - ((int64_t)1 << s) + 1 : v;
}

/* jpeg._refine_ac */
static int64_t refine_ac(jbits_t *bits, const huff_t *act, int32_t *blk, int ss, int se, int al, int64_t eobrun) {
    int32_t p1 = (int32_t)1 << al, m1 = -((int32_t)1 << al);
    int z = ss;
    if (!eobrun) {
        while (z <= se) {
            int rs = jb_huff(bits, act);
            if (bits->err) return 0;
            int s = rs & 15, r = rs >> 4;
            int32_t val = 0;
            if (s)
                val = jb_bits(bits, 1) ? p1 : m1;
            else if (r != 15) {
                eobrun = ((int64_t)1 << r) + jb_bits(bits, r);
                break;
            }
            while (z <= se) {
                int32_t *c = blk + ZIGZAG[z];
                if (*c) {
                    if (jb_bits(bits, 1) && (*c & p1) == 0)
                        *c += *c >= 0 ? p1 : m1;
                } else if (r == 0) {
                    if (val)
                        *c = val;
                    z++;
                    break;
                } else {
                    r--;
                }
                z++;
            }
        }
    }
    if (eobrun) {
        while (z <= se) {
            int32_t *c = blk + ZIGZAG[z];
            if (*c && jb_bits(bits, 1) && (*c & p1) == 0)
                *c += *c >= 0 ? p1 : m1;
            z++;
        }
        eobrun--;
    }
    return eobrun;
}

typedef struct {
    int h, v;
    int q[64];
    Py_ssize_t bpl, bpc, stride, rows;
    int32_t *coef;
} jcomp_t;

/* jpeg._decode_scan; returns 0, or -1 with an exception set */
static int decode_scan(PyObject *scan, jcomp_t *comps, int nc, Py_ssize_t mcus_x, Py_ssize_t mcus_y) {
    PyObject *idx_o = NULL, *tables_o = NULL, *data_o = NULL;
    huff_t *dct[4] = {0}, *act[4] = {0};
    int ret = -1;
    Py_ssize_t nfields = PySequence_Size(scan);
    if (nfields < 8) {
        value_error("bad JPEG scan");
        return -1;
    }
    idx_o = PySequence_GetItem(scan, 0);
    tables_o = PySequence_GetItem(scan, 1);
    data_o = PySequence_GetItem(scan, 7);
    long f[5];
    for (int i = 0; i < 5; i++) {
        PyObject *it = PySequence_GetItem(scan, 2 + i);
        if (!it) goto done;
        f[i] = PyLong_AsLong(it);
        Py_DECREF(it);
    }
    if (PyErr_Occurred() || !idx_o || !tables_o || !data_o || !PyBytes_Check(data_o))
        goto done;
    int ss = (int)f[0], se = (int)f[1], ah = (int)f[2], al = (int)f[3];
    Py_ssize_t restart = f[4];
    if (ss < 0 || se > 63 || ss > 63 || al < 0 || al > 15 || ah < 0) {
        value_error("bad JPEG spectral selection");
        goto done;
    }
    Py_ssize_t ns = PySequence_Size(idx_o);
    if (ns < 1 || ns > 4 || PySequence_Size(tables_o) < ns) {
        value_error("bad JPEG scan components");
        goto done;
    }
    int idx[4];
    for (Py_ssize_t i = 0; i < ns; i++) {
        PyObject *it = PySequence_GetItem(idx_o, i);
        if (!it) goto done;
        idx[i] = (int)PyLong_AsLong(it);
        Py_DECREF(it);
        if (PyErr_Occurred()) goto done;
        if (idx[i] < 0 || idx[i] >= nc) {
            value_error("bad JPEG scan component");
            goto done;
        }
        PyObject *pair = PySequence_GetItem(tables_o, i);
        if (!pair) goto done;
        PyObject *dt = PySequence_GetItem(pair, 0), *at = PySequence_GetItem(pair, 1);
        Py_DECREF(pair);
        if (!dt || !at) { Py_XDECREF(dt); Py_XDECREF(at); goto done; }
        if (ss == 0 && ah == 0)
            dct[i] = build_huffman(dt);
        if (se > 0 && !PyErr_Occurred())
            act[i] = build_huffman(at);
        Py_DECREF(dt);
        Py_DECREF(at);
        if (PyErr_Occurred()) goto done;
    }
    /* units: one block (single-component scan) or one MCU */
    Py_ssize_t nunits;
    int ublocks = 0, ucomp[64];
    if (ns == 1) {
        nunits = comps[idx[0]].bpl * comps[idx[0]].bpc;
        ublocks = 1;
        ucomp[0] = 0;
    } else {
        nunits = mcus_x * mcus_y;
        for (int i = 0; i < ns; i++)
            for (int k = 0; k < comps[idx[i]].h * comps[idx[i]].v; k++)
                ucomp[ublocks++] = i;
    }
    Py_ssize_t per = restart ? restart : nunits;
    const uint8_t *raw = (const uint8_t *)PyBytes_AsString(data_o);
    Py_ssize_t rlen = PyBytes_Size(data_o);
    uint8_t *seg = malloc((size_t)rlen + 1);
    if (!seg) {
        PyErr_NoMemory();
        goto done;
    }
    Py_ssize_t start = 0, scanpos = 0, interval = 0;
    for (;;) {
        /* next restart interval (jpeg._intervals): up to an RSTn marker, byte stuffing removed */
        Py_ssize_t i = scanpos, stop = rlen, next = -1;
        for (; i + 1 < rlen; i++) {
            if (raw[i] == 0xFF && raw[i + 1] >= 0xD0 && raw[i + 1] <= 0xD7) {
                stop = i;
                next = i + 2;
                break;
            }
        }
        Py_ssize_t n = 0;
        for (Py_ssize_t j = start; j < stop; j++) {
            seg[n++] = raw[j];
            if (raw[j] == 0xFF && j + 1 < stop && raw[j + 1] == 0)
                j++;
        }
        Py_ssize_t u0 = interval * per, u1 = u0 + per < nunits ? u0 + per : nunits;
        if (u0 >= nunits)
            break;
        jbits_t bits = {seg, n, 0, (int64_t)n * 8, 0};
        int64_t preds[4] = {0, 0, 0, 0}, eobrun = 0;
        for (Py_ssize_t u = u0; u < u1 && !bits.err; u++) {
            Py_ssize_t my = u / mcus_x, mx = u % mcus_x;
            int ui = 0;
            for (int bi = 0; bi < ublocks && !bits.err; bi++) {
                int i = ucomp[bi];
                jcomp_t *c = comps + idx[i];
                Py_ssize_t b;
                if (ns == 1) {
                    b = (u / c->bpl) * c->stride + u % c->bpl;
                } else {
                    if (bi == 0 || ucomp[bi - 1] != i)
                        ui = 0;
                    int j = ui / c->h, k = ui % c->h;
                    ui++;
                    b = (my * c->v + j) * c->stride + mx * c->h + k;
                }
                int32_t *blk = c->coef + b * 64;
                if (ss == 0) {
                    if (ah == 0) {
                        int t = jb_huff(&bits, dct[i]);
                        if (bits.err) break;
                        preds[i] += t ? jb_extend(&bits, t) : 0;
                        if (bits.err) break;
                        blk[0] = (int32_t)(preds[i] * ((int64_t)1 << al));
                    } else if (jb_bits(&bits, 1)) {
                        blk[0] |= (int32_t)1 << al;
                    }
                    if (se == 0)
                        continue;
                }
                if (ah == 0) {
                    if (eobrun) {
                        eobrun--;
                        continue;
                    }
                    int z = ss > 1 ? ss : 1;
                    while (z <= se) {
                        int rs = jb_huff(&bits, act[i]);
                        if (bits.err) break;
                        int s = rs & 15, r = rs >> 4;
                        if (!s) {
                            if (r < 15) {
                                eobrun = jb_bits(&bits, r) + ((int64_t)1 << r) - 1;
                                break;
                            }
                            z += 16;
                            continue;
                        }
                        z += r;
                        if (z > 63)
                            break;
                        blk[ZIGZAG[z]] = (int32_t)(jb_extend(&bits, s) * ((int64_t)1 << al));
                        z++;
                    }
                } else {
                    eobrun = refine_ac(&bits, act[i], blk, ss, se, al, eobrun);
                }
            }
        }
        interval++;
        if (next < 0)
            break;
        start = scanpos = next;
    }
    free(seg);
    ret = 0;
done:
    for (int i = 0; i < 4; i++) {
        free(dct[i]);
        free(act[i]);
    }
    Py_XDECREF(idx_o);
    Py_XDECREF(tables_o);
    Py_XDECREF(data_o);
    return ret;
}

static void idct_plane(const jcomp_t *c, uint8_t *plane) {
    Py_ssize_t width = c->stride * 8;
    for (Py_ssize_t b = 0; b < c->stride * c->rows; b++) {
        const int32_t *blk = c->coef + b * 64;
        int64_t coef[64];
        int ac = 0;
        for (int i = 0; i < 64; i++) {
            coef[i] = (int64_t)blk[i] * c->q[i];
            if (i && coef[i])
                ac = 1;
        }
        Py_ssize_t x0 = (b % c->stride) * 8, y0 = (b / c->stride) * 8;
        if (!ac) {
            double f = floor((double)coef[0] / 8 + 128.5);
            uint8_t v = f < 0 ? 0 : f > 255 ? 255 : (uint8_t)f;
            for (int y = 0; y < 8; y++)
                memset(plane + (y0 + y) * width + x0, v, 8);
            continue;
        }
        double rows[8][8];
        int valid[8];
        for (int v = 0; v < 8; v++) {
            const int64_t *r = coef + v * 8;
            valid[v] = 0;
            for (int u = 0; u < 8; u++)
                if (r[u])
                    valid[v] = 1;
            if (!valid[v])
                continue;
            for (int x = 0; x < 8; x++)
                rows[v][x] = 0.0;
            for (int u = 0; u < 8; u++)
                if (r[u]) {
                    double cu = (double)r[u];
                    for (int x = 0; x < 8; x++)
                        rows[v][x] = rows[v][x] + cu * COS8[u][x];
                }
        }
        for (int y = 0; y < 8; y++) {
            double acc[8] = {0, 0, 0, 0, 0, 0, 0, 0};
            for (int v = 0; v < 8; v++)
                if (valid[v]) {
                    double cv = COS8[v][y];
                    for (int x = 0; x < 8; x++)
                        acc[x] = acc[x] + cv * rows[v][x];
                }
            uint8_t *out = plane + (y0 + y) * width + x0;
            for (int x = 0; x < 8; x++) {
                double f = floor(acc[x] + 128.5);
                out[x] = f < 0 ? 0 : f > 255 ? 255 : (uint8_t)f;
            }
        }
    }
}

static inline uint8_t clamp255(int v) { return v < 0 ? 0 : v > 255 ? 255 : (uint8_t)v; }

/* jpeg._fancy: libjpeg's h2v1 / h2v2 upsampling */
static void fancy(const uint8_t *plane, Py_ssize_t pw, Py_ssize_t cw, Py_ssize_t ch, Py_ssize_t width,
                  Py_ssize_t height, int v2, uint8_t *out, int *cs, uint8_t *row) {
    for (Py_ssize_t y = 0; y < height; y++) {
        if (v2) {
            Py_ssize_t sy = (y >> 1) < ch - 1 ? (y >> 1) : ch - 1;
            Py_ssize_t fy = sy + ((y & 1) ? 1 : -1);
            fy = fy < 0 ? 0 : fy > ch - 1 ? ch - 1 : fy;
            for (Py_ssize_t i = 0; i < cw; i++)
                cs[i] = 3 * plane[sy * pw + i] + plane[fy * pw + i];
            row[0] = (uint8_t)((cs[0] * 4 + 8) >> 4);
            for (Py_ssize_t i = 1; i < cw; i++)
                row[2 * i] = (uint8_t)((3 * cs[i] + cs[i - 1] + 8) >> 4);
            for (Py_ssize_t i = 0; i + 1 < cw; i++)
                row[2 * i + 1] = (uint8_t)((3 * cs[i] + cs[i + 1] + 7) >> 4);
            row[2 * cw - 1] = (uint8_t)((cs[cw - 1] * 4 + 7) >> 4);
        } else {
            const uint8_t *r = plane + (y < ch - 1 ? y : ch - 1) * pw;
            row[0] = r[0];
            for (Py_ssize_t i = 1; i < cw; i++)
                row[2 * i] = (uint8_t)((3 * r[i] + r[i - 1] + 1) >> 2);
            for (Py_ssize_t i = 0; i + 1 < cw; i++)
                row[2 * i + 1] = (uint8_t)((3 * r[i] + r[i + 1] + 2) >> 2);
            row[2 * cw - 1] = r[cw - 1];
        }
        memcpy(out + y * width, row, (size_t)width);
    }
}

/* jpeg._jpeg_frame: decode every scan, inverse DCT, upsample, colour-convert -> interleaved bytes */
static PyObject *jpeg_frame(PyObject *mod, PyObject *args) {
    Py_ssize_t width, height;
    PyObject *comps_o, *scans_o;
    int transform;
    if (!PyArg_ParseTuple(args, "nnOOi", &width, &height, &comps_o, &scans_o, &transform))
        return NULL;
    if (width <= 0 || height <= 0 || height > MAX_PIXELS / width)
        return value_error("bad JPEG size");
    Py_ssize_t nc = PySequence_Size(comps_o);
    if (nc < 1 || nc > 4)
        return value_error("bad JPEG component count");
    jcomp_t comps[4];
    memset(comps, 0, sizeof(comps));
    PyObject *result = NULL;
    uint8_t *planes[4] = {0}, *full[4] = {0}, *row = NULL;
    int *cs = NULL;
    int hmax = 1, vmax = 1;
    for (Py_ssize_t i = 0; i < nc; i++) {
        PyObject *c = PySequence_GetItem(comps_o, i);
        if (!c) goto done;
        PyObject *ho = PySequence_GetItem(c, 0), *vo = PySequence_GetItem(c, 1), *qo = PySequence_GetItem(c, 2);
        Py_DECREF(c);
        if (!ho || !vo || !qo) { Py_XDECREF(ho); Py_XDECREF(vo); Py_XDECREF(qo); goto done; }
        comps[i].h = (int)PyLong_AsLong(ho);
        comps[i].v = (int)PyLong_AsLong(vo);
        int qok = PySequence_Size(qo) >= 64;
        for (int k = 0; qok && k < 64; k++) {
            PyObject *it = PySequence_GetItem(qo, k);
            if (!it) { qok = 0; break; }
            comps[i].q[k] = (int)PyLong_AsLong(it);
            Py_DECREF(it);
        }
        Py_DECREF(ho); Py_DECREF(vo); Py_DECREF(qo);
        if (PyErr_Occurred()) goto done;
        if (!qok || comps[i].h < 1 || comps[i].h > 4 || comps[i].v < 1 || comps[i].v > 4) {
            value_error("bad JPEG component");
            goto done;
        }
        if (comps[i].h > hmax) hmax = comps[i].h;
        if (comps[i].v > vmax) vmax = comps[i].v;
    }
    Py_ssize_t mcus_x = (width + 8 * hmax - 1) / (8 * hmax), mcus_y = (height + 8 * vmax - 1) / (8 * vmax);
    for (Py_ssize_t i = 0; i < nc; i++) {
        jcomp_t *c = comps + i;
        c->bpl = ((width * c->h + hmax - 1) / hmax + 7) / 8;
        c->bpc = ((height * c->v + vmax - 1) / vmax + 7) / 8;
        c->stride = mcus_x * c->h;
        c->rows = mcus_y * c->v;
        c->coef = calloc((size_t)(c->stride * c->rows * 64), sizeof(int32_t));
        if (!c->coef) {
            PyErr_NoMemory();
            goto done;
        }
    }
    Py_ssize_t nscans = PySequence_Size(scans_o);
    if (nscans < 0) goto done;
    for (Py_ssize_t s = 0; s < nscans; s++) {
        PyObject *scan = PySequence_GetItem(scans_o, s);
        if (!scan) goto done;
        int r = decode_scan(scan, comps, (int)nc, mcus_x, mcus_y);
        Py_DECREF(scan);
        if (r < 0) goto done;
    }
    for (Py_ssize_t i = 0; i < nc; i++) {
        jcomp_t *c = comps + i;
        planes[i] = malloc((size_t)(c->stride * 8 * c->rows * 8));
        full[i] = malloc((size_t)(width * height));
        if (!planes[i] || !full[i]) {
            PyErr_NoMemory();
            goto done;
        }
        idct_plane(c, planes[i]);
        free(c->coef);
        c->coef = NULL;
    }
    row = malloc((size_t)(2 * width + 16));
    cs = malloc(sizeof(int) * (size_t)(width + 16));
    if (!row || !cs) {
        PyErr_NoMemory();
        goto done;
    }
    for (Py_ssize_t i = 0; i < nc; i++) {
        jcomp_t *c = comps + i;
        Py_ssize_t pw = c->stride * 8;
        if (c->h == hmax && c->v == vmax) {
            for (Py_ssize_t y = 0; y < height; y++)
                memcpy(full[i] + y * width, planes[i] + y * pw, (size_t)width);
        } else if (hmax == 2 * c->h && (vmax == c->v || vmax == 2 * c->v)) {
            Py_ssize_t cw = (width * c->h + hmax - 1) / hmax, ch = (height * c->v + vmax - 1) / vmax;
            fancy(planes[i], pw, cw, ch, width, height, vmax == 2 * c->v, full[i], cs, row);
        } else {
            for (Py_ssize_t y = 0; y < height; y++) {
                Py_ssize_t sy = y * c->v / vmax;
                for (Py_ssize_t x = 0; x < width; x++)
                    full[i][y * width + x] = planes[i][sy * pw + x * c->h / hmax];
            }
        }
    }
    if (transform && (nc == 3 || nc == 4)) {
        for (Py_ssize_t p = 0; p < width * height; p++) {
            int y = full[0][p], cb = full[1][p], cr = full[2][p];
            uint8_t r = clamp255((int)(y + 1.402 * (cr - 128) + 0.5));
            uint8_t g = clamp255((int)(y - 0.344136 * (cb - 128) - 0.714136 * (cr - 128) + 0.5));
            uint8_t b = clamp255((int)(y + 1.772 * (cb - 128) + 0.5));
            if (nc == 4) {
                r = 255 - r;
                g = 255 - g;
                b = 255 - b;
            }
            full[0][p] = r;
            full[1][p] = g;
            full[2][p] = b;
        }
    }
    result = PyBytes_FromStringAndSize(NULL, width * height * nc);
    if (result) {
        uint8_t *o = (uint8_t *)PyBytes_AsString(result);
        for (Py_ssize_t p = 0; p < width * height; p++)
            for (Py_ssize_t i = 0; i < nc; i++)
                o[p * nc + i] = full[i][p];
    }
done:
    for (int i = 0; i < 4; i++) {
        free(comps[i].coef);
        free(planes[i]);
        free(full[i]);
    }
    free(row);
    free(cs);
    return result;
}

/* ------------------------------------------------------------------ JPEG encoding */

typedef struct {
    uint8_t *d;
    Py_ssize_t n, cap;
    uint64_t acc;
    int nbits;
    int err;
} jw_t;

static void jw_put(jw_t *w, uint32_t code, int n) {
    w->acc = (w->acc << n) | code;
    w->nbits += n;
    while (w->nbits >= 8) {
        w->nbits -= 8;
        uint8_t byte = (uint8_t)(w->acc >> w->nbits);
        if (w->n + 2 > w->cap) {
            Py_ssize_t cap = w->cap * 2 + 4096;
            uint8_t *d = realloc(w->d, (size_t)cap);
            if (!d) {
                w->err = 1;
                return;
            }
            w->d = d;
            w->cap = cap;
        }
        w->d[w->n++] = byte;
        if (byte == 255)
            w->d[w->n++] = 0;
    }
    w->acc &= (((uint64_t)1) << w->nbits) - 1;
}

static int read_table(PyObject *seq, int *out, Py_ssize_t n) {
    if (PySequence_Size(seq) < n) {
        value_error("bad JPEG encoder table");
        return -1;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *it = PySequence_GetItem(seq, i);
        if (!it)
            return -1;
        out[i] = (int)PyLong_AsLong(it);
        Py_DECREF(it);
        if (PyErr_Occurred())
            return -1;
    }
    return 0;
}

static inline uint8_t clamp_floor(double v) {
    double f = floor(v);
    return f < 0 ? 0 : f > 255 ? 255 : (uint8_t)f;
}

/* jpeg._jpeg_encode_scan: colour conversion, 4:2:0 subsampling, forward DCT, quantisation and
   Huffman coding of one interleaved baseline scan */
static PyObject *jpeg_encode_scan(PyObject *mod, PyObject *args) {
    Py_ssize_t width, height, len;
    int ncomp;
    PyObject *samples_o, *tables_o, *huffs_o;
    const uint8_t *samples;
    if (!PyArg_ParseTuple(args, "nniOOO", &width, &height, &ncomp, &samples_o, &tables_o, &huffs_o) ||
        get_bytes(samples_o, &samples, &len) < 0)
        return NULL;
    if ((ncomp != 1 && ncomp != 3) || width <= 0 || height <= 0 || height > MAX_PIXELS / width ||
        len < width * height * ncomp)
        return value_error("bad image for the JPEG encoder");
    int ntab = ncomp == 1 ? 1 : 2;
    int q[2][64], dcc[2][256], dcl[2][256], acc_[2][256], acl[2][256];
    for (int t = 0; t < ntab; t++) {
        PyObject *qt = PySequence_GetItem(tables_o, t), *hp = PySequence_GetItem(huffs_o, t);
        PyObject *dc = hp ? PySequence_GetItem(hp, 0) : NULL, *ac = hp ? PySequence_GetItem(hp, 1) : NULL;
        PyObject *dcc_o = dc ? PySequence_GetItem(dc, 0) : NULL, *dcl_o = dc ? PySequence_GetItem(dc, 1) : NULL;
        PyObject *acc_o = ac ? PySequence_GetItem(ac, 0) : NULL, *acl_o = ac ? PySequence_GetItem(ac, 1) : NULL;
        int bad = !qt || !dcc_o || !dcl_o || !acc_o || !acl_o || read_table(qt, q[t], 64) < 0 ||
                  read_table(dcc_o, dcc[t], 256) < 0 || read_table(dcl_o, dcl[t], 256) < 0 ||
                  read_table(acc_o, acc_[t], 256) < 0 || read_table(acl_o, acl[t], 256) < 0;
        Py_XDECREF(qt); Py_XDECREF(hp); Py_XDECREF(dc); Py_XDECREF(ac);
        Py_XDECREF(dcc_o); Py_XDECREF(dcl_o); Py_XDECREF(acc_o); Py_XDECREF(acl_o);
        if (bad)
            return NULL;
        for (int k = 0; k < 64; k++)
            if (q[t][k] < 1)
                return value_error("bad JPEG quantisation table");
    }
    Py_ssize_t pw[3], ph[3];
    uint8_t *planes[3] = {0};
    jw_t w = {NULL, 0, 0, 0, 0, 0};
    PyObject *result = NULL;
    Py_ssize_t npx = width * height;
    if (ncomp == 1) {
        planes[0] = malloc((size_t)npx);
        if (!planes[0]) goto nomem;
        memcpy(planes[0], samples, (size_t)npx);
        pw[0] = width;
        ph[0] = height;
    } else {
        uint8_t *cb = malloc((size_t)npx), *cr = malloc((size_t)npx);
        planes[0] = malloc((size_t)npx);
        Py_ssize_t cw = (width + 1) / 2, ch = (height + 1) / 2;
        planes[1] = malloc((size_t)(cw * ch));
        planes[2] = malloc((size_t)(cw * ch));
        if (!cb || !cr || !planes[0] || !planes[1] || !planes[2]) {
            free(cb);
            free(cr);
            goto nomem;
        }
        for (Py_ssize_t i = 0; i < npx; i++) {
            double R = samples[3 * i], G = samples[3 * i + 1], B = samples[3 * i + 2];
            planes[0][i] = clamp_floor(0.299 * R + 0.587 * G + 0.114 * B + 0.5);
            cb[i] = clamp_floor(-0.168736 * R - 0.331264 * G + 0.5 * B + 128.5);
            cr[i] = clamp_floor(0.5 * R - 0.418688 * G - 0.081312 * B + 128.5);
        }
        for (int c = 0; c < 2; c++) {
            const uint8_t *src = c ? cr : cb;
            uint8_t *dst = planes[1 + c];
            for (Py_ssize_t j = 0; j < ch; j++) {
                const uint8_t *r0 = src + 2 * j * width;
                const uint8_t *r1 = src + (2 * j + 1 < height ? 2 * j + 1 : height - 1) * width;
                for (Py_ssize_t i = 0; i < cw; i++) {
                    Py_ssize_t a = 2 * i, b = 2 * i + 1 < width ? 2 * i + 1 : width - 1;
                    dst[j * cw + i] = (uint8_t)((r0[a] + r0[b] + r1[a] + r1[b] + 2) >> 2);
                }
            }
        }
        free(cb);
        free(cr);
        pw[0] = width;
        ph[0] = height;
        pw[1] = pw[2] = cw;
        ph[1] = ph[2] = ch;
    }
    static const int L1[1][3] = {{0, 0, 0}};
    static const int L3[6][3] = {{0, 0, 0}, {0, 1, 0}, {0, 0, 1}, {0, 1, 1}, {1, 0, 0}, {2, 0, 0}};
    const int(*layout)[3] = ncomp == 1 ? L1 : L3;
    int nblocks = ncomp == 1 ? 1 : 6, mcu = ncomp == 1 ? 8 : 16;
    int64_t preds[3] = {0, 0, 0};
    for (Py_ssize_t my = 0; my < height; my += mcu) {
        for (Py_ssize_t mx = 0; mx < width; mx += mcu) {
            for (int bi = 0; bi < nblocks; bi++) {
                int p = layout[bi][0], scale = p == 0 ? 1 : 2, t = p == 0 ? 0 : 1;
                Py_ssize_t x0 = mx / scale + 8 * layout[bi][1], y0 = my / scale + 8 * layout[bi][2];
                double rows[8][8];
                for (int j = 0; j < 8; j++) {
                    Py_ssize_t yy = y0 + j < ph[p] - 1 ? y0 + j : ph[p] - 1;
                    const uint8_t *src = planes[p] + yy * pw[p];
                    int f[8];
                    for (int i = 0; i < 8; i++)
                        f[i] = (int)src[x0 + i < pw[p] - 1 ? x0 + i : pw[p] - 1] - 128;
                    for (int u = 0; u < 8; u++) {
                        double sum = 0.0;
                        for (int x = 0; x < 8; x++)
                            sum = sum + f[x] * COS8[u][x];
                        rows[j][u] = sum;
                    }
                }
                int zz[64];
                for (int k = 0; k < 64; k++) {
                    int z = ZIGZAG[k], v = z >> 3, u = z & 7;
                    double coef = 0.0;
                    for (int j = 0; j < 8; j++)
                        coef = coef + COS8[v][j] * rows[j][u];
                    double tq = coef / q[t][z];
                    double m = floor(fabs(tq) + 0.5);
                    int mi = m > 1023 ? 1023 : (int)m;
                    zz[k] = tq >= 0 ? mi : -mi;
                }
                int64_t diff = zz[0] - preds[p];
                preds[p] = zz[0];
                int64_t ad = diff < 0 ? -diff : diff;
                int n = 0;
                while (ad >> n)
                    n++;
                jw_put(&w, (uint32_t)dcc[t][n], dcl[t][n]);
                if (n)
                    jw_put(&w, (uint32_t)(diff >= 0 ? diff : diff + ((int64_t)1 << n) - 1), n);
                int run = 0;
                for (int k = 1; k < 64; k++) {
                    int v = zz[k];
                    if (!v) {
                        run++;
                        continue;
                    }
                    while (run > 15) {
                        jw_put(&w, (uint32_t)acc_[t][0xF0], acl[t][0xF0]);
                        run -= 16;
                    }
                    int av = v < 0 ? -v : v, s = 0;
                    while (av >> s)
                        s++;
                    jw_put(&w, (uint32_t)acc_[t][run << 4 | s], acl[t][run << 4 | s]);
                    jw_put(&w, (uint32_t)(v >= 0 ? v : v + (1 << s) - 1), s);
                    run = 0;
                }
                if (run)
                    jw_put(&w, (uint32_t)acc_[t][0], acl[t][0]);
                if (w.err) goto nomem;
            }
        }
    }
    if (w.nbits)
        jw_put(&w, (1u << (8 - w.nbits)) - 1, 8 - w.nbits);
    if (w.err) goto nomem;
    result = PyBytes_FromStringAndSize((const char *)w.d, w.n);
    goto done;
nomem:
    PyErr_NoMemory();
done:
    for (int i = 0; i < 3; i++)
        free(planes[i]);
    free(w.d);
    return result;
}

/* ------------------------------------------------------------------ colour */

/* images._py_cmyk_to_rgb */
static PyObject *cmyk_to_rgb(PyObject *mod, PyObject *arg) {
    const uint8_t *p;
    Py_ssize_t n;
    if (get_bytes(arg, &p, &n) < 0)
        return NULL;
    Py_ssize_t px = n / 4;
    PyObject *out = PyBytes_FromStringAndSize(NULL, px * 3);
    if (!out)
        return NULL;
    uint8_t *o = (uint8_t *)PyBytes_AsString(out);
    for (Py_ssize_t i = 0; i < px; i++, p += 4, o += 3) {
        unsigned k = p[3];
        for (int c = 0; c < 3; c++) {
            unsigned v = p[c] + k;
            o[c] = (uint8_t)(255 - (v > 255 ? 255 : v));
        }
    }
    return out;
}

/* ------------------------------------------------------------------ module */

static PyMethodDef methods[] = {
    {"t1_block", t1_block, METH_VARARGS,
     "t1_block(data, segs, w, h, orient, numbps, style, roi, rev, scale) -> coefficients"},
    {"idwt_level", idwt_level, METH_VARARGS, "idwt_level(ll, hl, lh, hh, u0, v0, u1, v1, rev) -> samples"},
    {"inverse_mct", inverse_mct, METH_VARARGS, "inverse_mct(y0, y1, y2, rev) -> (c0, c1, c2)"},
    {"to_samples", to_samples, METH_VARARGS, "to_samples(vals, depth, signed, rev) -> bytes"},
    {"jpeg_frame", jpeg_frame, METH_VARARGS, "jpeg_frame(width, height, comps, scans, transform) -> bytes"},
    {"cmyk_to_rgb", cmyk_to_rgb, METH_O, "cmyk_to_rgb(data) -> RGB bytes"},
    {"jpeg_encode_scan", jpeg_encode_scan, METH_VARARGS,
     "jpeg_encode_scan(width, height, ncomp, samples, tables, huffs) -> entropy-coded bytes"},
    {NULL, NULL, 0, NULL}};

static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_speedups",
                                    "Optional compiled kernels for p2d's image codecs.", -1, methods,
                                    NULL, NULL, NULL, NULL};

PyMODINIT_FUNC PyInit__speedups(void) {
    for (int st = 0; st < 94; st++) {
        AFTER_MPS[st] = (uint8_t)(NMPS[st >> 1] << 1 | (st & 1));
        AFTER_LPS[st] = (uint8_t)(NLPS[st >> 1] << 1 | ((st & 1) ^ (st >> 1 == 0 || st >> 1 == 6 || st >> 1 == 14)));
    }
    build_t1_tables();
    for (int k = 0; k < 8; k++)
        for (int n = 0; n < 8; n++)
            COS8[k][n] = (k == 0 ? sqrt(0.5) : 1.0) * cos((double)((2 * n + 1) * k) * M_PI / 16) / 2;
    PyObject *m = PyModule_Create(&module);
    if (!m)
        return NULL;
    PyObject *mq = PyType_FromSpec(&MQ_spec);
    if (!mq || PyModule_AddObject(m, "MQ", mq) < 0) {
        Py_XDECREF(mq);
        Py_DECREF(m);
        return NULL;
    }
    return m;
}
