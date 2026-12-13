// Stateless CPython writer. All references are borrowed for this call only.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <string.h>

enum { WIDTH=6, LIMIT=65536 };

static int matrix(PyObject *obj, Py_buffer *b, Py_ssize_t count) {
    if (PyObject_GetBuffer(obj,b,PyBUF_C_CONTIGUOUS | PyBUF_FORMAT |
                           PyBUF_WRITABLE) < 0) return 0;
    if (b->ndim!=2 || b->shape[0]!=count || b->shape[1]!=WIDTH ||
        b->itemsize!=sizeof(double) || strcmp(b->format,"d") ||
        b->len!=count*WIDTH*(Py_ssize_t)sizeof(double)) {
        PyErr_SetString(PyExc_ValueError,"expected contiguous native float64 rows");
        return 0;
    }
    return 1;
}

static PyObject *prepare(PyObject *self, PyObject *args) {
    PyObject *keys,*records,*fields,*output;
    if (!PyArg_ParseTuple(args,"O!O!O!O",&PyList_Type,&keys,&PyList_Type,&records,
                          &PyTuple_Type,&fields,&output)) return NULL;
    Py_ssize_t n=PyList_GET_SIZE(keys);
    if (n<128 || n>LIMIT || n!=PyList_GET_SIZE(records) || PyTuple_GET_SIZE(fields)!=6)
        Py_RETURN_NONE;
    Py_buffer dst={0};
    PyObject *result=NULL;
    if (!matrix(output,&dst,n)) goto done;
    for (Py_ssize_t i=0;i<n;i++) {
        PyObject *row=PyList_GET_ITEM(records,i), *v[8], *box;
        v[0]=PyList_GET_ITEM(keys,i);
        if (!PyDict_CheckExact(row) || !PyUnicode_CheckExact(v[0])) goto fallback;
        // cx, cy, vx, vy, pts, box
        for (int k=0;k<6;k++) {
            v[k+1]=PyDict_GetItemWithError(row,PyTuple_GET_ITEM(fields,k));
            if (!v[k+1]) goto fallback;
        }
        box=v[6];
        if (!PyList_CheckExact(box) || PyList_GET_SIZE(box)!=4) goto fallback;
        v[6]=PyList_GET_ITEM(box,2);
        v[7]=PyList_GET_ITEM(box,3);
        double nums[7];
        for (int k=0;k<7;k++) {
            PyObject *value=v[k+1];
            if (!PyFloat_CheckExact(value) && !PyLong_CheckExact(value)) goto fallback;
            nums[k]=PyFloat_AsDouble(value);
            if (PyErr_Occurred()) goto done;
            if (!isfinite(nums[k])) goto fallback;
        }
        if (nums[6]>nums[5]) nums[5]=nums[6];
        memcpy((char *)dst.buf+i*WIDTH*sizeof(double),nums,WIDTH*sizeof(double));
    }
    result=Py_NewRef(Py_True);
    goto done;
fallback:
    if (!PyErr_Occurred()) result=Py_NewRef(Py_None);
done:
    if (dst.obj) PyBuffer_Release(&dst);
    return result;
}

static PyMethodDef methods[] = {
    {"prepare",prepare,METH_VARARGS,"Write current numeric rows, or return None for NumPy."},
    {NULL,NULL,0,NULL}
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_direct_rows", NULL, -1, methods
};
PyMODINIT_FUNC PyInit__direct_rows(void) { return PyModule_Create(&module); }
