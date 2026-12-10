#include <node_api.h>
#include <cblas.h>

static napi_value dgemm(napi_env env, napi_callback_info info) {
    size_t argc = 4;
    napi_value args[4], result;
    double dimension;
    if (napi_get_cb_info(env, info, &argc, args, NULL, NULL) != napi_ok ||
        argc != 4 || napi_get_value_double(env, args[0], &dimension) != napi_ok ||
        !(dimension >= 1 && dimension <= 4096) || (int)dimension != dimension) {
        napi_throw_range_error(env, NULL, "Expected a square dimension from 1 to 4096");
        return NULL;
    }
    int n = (int)dimension;
    void *matrix[3];
    for (size_t i = 0; i < 3; i++) {
        napi_typedarray_type type;
        size_t length;
        if (napi_get_typedarray_info(env, args[i + 1], &type, &length,
                                     &matrix[i], NULL, NULL) != napi_ok ||
            type != napi_float64_array || length != (size_t)n * n || !matrix[i]) {
            napi_throw_type_error(env, NULL, "Expected three square Float64Array buffers");
            return NULL;
        }
    }
    cblas_dgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans, n, n, n,
                1.0, matrix[0], n, matrix[1], n, 0.0, matrix[2], n);
    napi_get_undefined(env, &result);
    return result;
}

static napi_value init(napi_env env, napi_value exports) {
    napi_value fn;
    if (napi_create_function(env, "dgemm", NAPI_AUTO_LENGTH, dgemm, NULL, &fn) != napi_ok ||
        napi_set_named_property(env, exports, "dgemm", fn) != napi_ok) return NULL;
    return exports;
}

NAPI_MODULE(blas, init)
