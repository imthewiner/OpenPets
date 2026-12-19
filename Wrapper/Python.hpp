#pragma once
#define Py_LIMITED_API 0x030D0000
#include <Python.h>

#ifndef Py_IsNone
#define Py_IsNone(o) (o == Py_None)
#endif