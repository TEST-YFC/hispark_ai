/**
 * Copyright (c) 2026-2026 HiSilicon (Shanghai) Technologies Co., Ltd. All rights reserved.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
#include "osal_debug.h"
#include "cmsis_os2.h"
#include "securec.h"

#include <stdarg.h>
#include "los_task.h"
#include "los_memory.h"
#include "watchdog.h"

#include <string.h>
#include <stdio.h>

#include "ai.h"
#include "tcxo.h"
#include "ai_infer.h"
#include "ai_dump.h"
#include "ai_common.h"

typedef struct {
    OH_AI_ModelHandle model;
    OH_AI_ContextHandle context;
    OH_AI_TensorHandleArray inputs;
    OH_AI_TensorHandleArray outputs;
} ai_infer_param;

/* Boot creates these objects before the scheduler starts. Once running,
 * the mutex serializes owner transitions. Only the reserved owner may
 * touch the model, tensors and runtime, including failure cleanup. */
typedef enum {
    AI_IDLE,
    AI_PERFORMANCE,
    AI_STOPPING,
    AI_ACCURACY,
    AI_ACCURACY_BUSY,
    AI_CLEANUP_FAILED
} ai_runtime_state;

static osMutexId_t g_ai_lock;
static osEventFlagsId_t g_perf_events;
static ai_runtime_state g_ai_state = AI_IDLE;
static uint32_t g_perf_waiters;

#define HS_PERF_DONE 1U
#define HS_PERF_STOP_TIMEOUT_SEC 120U

static bool ai_lock(void)
{
    return g_ai_lock != NULL && osMutexAcquire(g_ai_lock, osWaitForever) == osOK;
}

static void ai_unlock(void)
{
    if (osMutexRelease(g_ai_lock) != osOK) {
        osal_printk("[AI_MCU] Runtime mutex release failed\n");
    }
}

static ai_infer_param g_ai_infer_param = { 0 };
static bool g_ai_runtime_initialized = false;

static MS_AI_DUMP_DType tensor_dump_type(OH_AI_TensorHandle tensor)
{
    switch (OH_AI_TensorGetDataType(tensor)) {
        case OH_AI_DATATYPE_NUMBERTYPE_INT8: return MS_AI_DUMP_INT8;
        case OH_AI_DATATYPE_NUMBERTYPE_UINT8: return MS_AI_DUMP_UINT8;
        case OH_AI_DATATYPE_NUMBERTYPE_FLOAT32: return MS_AI_DUMP_FLOAT;
        default: return MS_AI_DUMP_UNKNOWN;
    }
}

static MS_AI_INFER_Status MS_AI_INFER_DumpOutput(OH_AI_TensorHandle tensor)
{
    void *out_data = OH_AI_TensorGetMutableData(tensor);
    if (out_data == NULL) {
        osal_printk("[ERROR] OH_AI_TensorGetMutableData failed\n");
        return MS_AI_INFER_STATUS_FAILED;
    }
    MS_AI_DUMPInfo info = { .name = "output", .dtype = tensor_dump_type(tensor) };
    size_t bytes = OH_AI_TensorGetDataSize(tensor);
    if (info.dtype == MS_AI_DUMP_UNKNOWN || bytes == 0) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    MS_AI_DUMP_Status res = MS_AI_DUMP_Data_With_Info(out_data, bytes, &info);
    if (res != MS_AI_DUMP_STATUS_SUCCESS) {
        osal_printk("[ERROR] OH_AI_TensorGetMutableData failed\n");
        return MS_AI_INFER_STATUS_FAILED;
    }
    return MS_AI_INFER_STATUS_SUCCESS;
}


static MS_AI_INFER_Status MS_AI_INFER_CopyInputData(DumpInfo_t *dump_info_pool)
{
    for (size_t i = 0; i < g_ai_infer_param.inputs.handle_num; i++) {
        OH_AI_TensorHandle tensor = g_ai_infer_param.inputs.handle_list[i];
        size_t bytes = OH_AI_TensorGetDataSize(tensor);
        if (dump_info_pool[i].dtype != tensor_dump_type(tensor) || bytes == 0 || bytes > dump_info_pool[i].offset) {
            osal_printk("[ERROR] AI input type or size mismatch\n");
            return MS_AI_INFER_STATUS_FAILED;
        }
        void *input = OH_AI_TensorGetMutableData(tensor);
        if (input == NULL) {
            return MS_AI_INFER_STATUS_FAILED;
        }
        errcode_t res = uapi_sfc_reg_read(dump_info_pool[i].base, input, bytes);
        if (res != ERRCODE_SUCC) {
            return MS_AI_INFER_STATUS_FAILED;
        }
    }
    return MS_AI_INFER_STATUS_SUCCESS;
}


static MS_AI_INFER_Status ai_runtime_destroy(void);

static MS_AI_INFER_Status ai_runtime_init(void)
{
    if (g_ai_runtime_initialized) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    /* OH_AI_Init */
    OH_AI_Status res = OH_AI_Init(NULL, 0);
    if (res != OH_AI_STATUS_SUCCESS) {
        osal_printk("[ERROR] OH_AI_Init failed\n");
        return MS_AI_INFER_STATUS_FAILED;
    }
    g_ai_runtime_initialized = true;
    /* 1. Init */
    OH_AI_ModelHandle model = OH_AI_ModelCreate();
    g_ai_infer_param.model = model;
    if (model == NULL) {
        osal_printk("[ERROR] OH_AI_ModelCreate failed\n");
        (void)ai_runtime_destroy();
        return MS_AI_INFER_STATUS_FAILED;
    }
    OH_AI_ContextHandle context = OH_AI_ContextCreate();
    g_ai_infer_param.context = context;
    if (context == NULL) {
        osal_printk("[ERROR] OH_AI_ContextCreate failed\n");
        (void)ai_runtime_destroy();
        return MS_AI_INFER_STATUS_FAILED;
    }
    OH_AI_Status ret = OH_AI_ModelBuild(g_ai_infer_param.model, NULL, 0, g_ai_infer_param.context);
    if (ret != OH_AI_STATUS_SUCCESS) {
        osal_printk("[ERROR] OH_AI_ModelBuild failed (%d)\n", ret);
        (void)ai_runtime_destroy();
        return MS_AI_INFER_STATUS_FAILED;
    }
    OH_AI_TensorHandleArray inputs = OH_AI_ModelGetInputs(g_ai_infer_param.model);
    g_ai_infer_param.inputs = inputs;
    if (inputs.handle_list == NULL) {
        osal_printk("[ERROR] OH_AI_ModelGetInputs failed\n");
        (void)ai_runtime_destroy();
        return MS_AI_INFER_STATUS_FAILED;
    }
    OH_AI_TensorHandleArray outputs = OH_AI_ModelGetOutputs(g_ai_infer_param.model);
    g_ai_infer_param.outputs = outputs;
    if (outputs.handle_list == NULL) {
        osal_printk("[AI_MCU] OH_AI_ModelGetOutputs failed\n");
        (void)ai_runtime_destroy();
        return MS_AI_INFER_STATUS_FAILED;
    }
    return MS_AI_INFER_STATUS_SUCCESS;
}


static MS_AI_INFER_Status ai_runtime_destroy(void)
{
    MS_AI_INFER_Status result = MS_AI_INFER_STATUS_SUCCESS;
    if (g_ai_infer_param.model != NULL) {
        (void)OH_AI_ModelDestroy(&(g_ai_infer_param.model));
    }
    if (g_ai_infer_param.context != NULL) {
        (void)OH_AI_ContextDestroy(&(g_ai_infer_param.context));
    }
    if (g_ai_runtime_initialized) {
        if (OH_AI_Deinit() != OH_AI_STATUS_SUCCESS) {
            result = MS_AI_INFER_STATUS_FAILED;
        } else {
            g_ai_runtime_initialized = false;
        }
    }
    g_ai_infer_param = (ai_infer_param){0};
    return result;
}

static MS_AI_INFER_Status hs_perf_prepare_inputs(void)
{
    if (g_ai_infer_param.inputs.handle_list == NULL || g_ai_infer_param.inputs.handle_num == 0) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    for (size_t i = 0; i < g_ai_infer_param.inputs.handle_num; ++i) {
        OH_AI_TensorHandle tensor = g_ai_infer_param.inputs.handle_list[i];
        if (tensor == NULL) {
            return MS_AI_INFER_STATUS_FAILED;
        }
        void *data = OH_AI_TensorGetMutableData(tensor);
        size_t bytes = OH_AI_TensorGetDataSize(tensor);
        if (data == NULL || bytes == 0 || memset_s(data, bytes, 0, bytes) != EOK) {
            return MS_AI_INFER_STATUS_FAILED;
        }
    }
    return MS_AI_INFER_STATUS_SUCCESS;
}

static MS_AI_INFER_Status hs_perf_predict(uint64_t *elapsed_us)
{
    if (elapsed_us == NULL || g_ai_infer_param.model == NULL ||
        g_ai_infer_param.inputs.handle_list == NULL || g_ai_infer_param.outputs.handle_list == NULL) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    uint64_t start = uapi_tcxo_get_us();
    OH_AI_Status ret = OH_AI_ModelPredict(g_ai_infer_param.model, g_ai_infer_param.inputs,
        &g_ai_infer_param.outputs);
    *elapsed_us = uapi_tcxo_get_us() - start;
    return ret == OH_AI_STATUS_SUCCESS ? MS_AI_INFER_STATUS_SUCCESS : MS_AI_INFER_STATUS_FAILED;
}

static MS_AI_INFER_Status hs_perf_validate_outputs(void)
{
    if (g_ai_infer_param.outputs.handle_list == NULL || g_ai_infer_param.outputs.handle_num == 0) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    for (size_t i = 0; i < g_ai_infer_param.outputs.handle_num; ++i) {
        OH_AI_TensorHandle tensor = g_ai_infer_param.outputs.handle_list[i];
        if (tensor == NULL || OH_AI_TensorGetMutableData(tensor) == NULL ||
            OH_AI_TensorGetDataSize(tensor) == 0) {
            return MS_AI_INFER_STATUS_FAILED;
        }
    }
    return MS_AI_INFER_STATUS_SUCCESS;
}

static MS_AI_INFER_Status ai_runtime_infer(AI_File_Handle handle)
{
    AI_Input_Store_Table *input_sys = (AI_Input_Store_Table *)handle;
    if (input_sys == NULL) {
        osal_printk("[ERROR] AI_File_Handle nullptr\n");
        return MS_AI_INFER_STATUS_FAILED;
    }
    DumpInfo_t *dump_info_pool = input_sys->dump_item;
    if (dump_info_pool == NULL) {
        osal_printk("[ERROR] dump_info_pool nullptr\n");
        return MS_AI_INFER_STATUS_FAILED;
    }
    uint16_t input_size = input_sys->input_num;
    if (input_size < 1 || input_size > AI_DUMP_MAX_INPUT_NUM || input_size != g_ai_infer_param.inputs.handle_num) {
        osal_printk("[ERROR] input_size (%u) invalid. Expect (0, %u], equal with (%u)\n", input_size, AI_DUMP_MAX_INPUT_NUM,
            (unsigned int)g_ai_infer_param.inputs.handle_num);
        return MS_AI_INFER_STATUS_FAILED;
    }

    /* 1. Malloc Buffer & Copy Data */
    MS_AI_INFER_Status infer_res = MS_AI_INFER_CopyInputData(dump_info_pool);
    if (infer_res != MS_AI_INFER_STATUS_SUCCESS) {
        osal_printk("[ERROR] infer_res failed\n");
        return MS_AI_INFER_STATUS_FAILED;
    }

    /* 2. AI Infer */
    uint64_t start = uapi_tcxo_get_count();
    OH_AI_Status ret = OH_AI_ModelPredict(g_ai_infer_param.model, g_ai_infer_param.inputs, &(g_ai_infer_param.outputs));
    uint64_t end = uapi_tcxo_get_count();
    if (ret != OH_AI_STATUS_SUCCESS) {
        osal_printk("[ERROR] OH_AI_ModelPredict failed (%d)\n", ret);
        return MS_AI_INFER_STATUS_FAILED;
    }
    osal_printk("[TCXO] %llu ticks\n", (unsigned long long)(end - start));

    /* 3. Output */
    for (size_t i = 0; i < g_ai_infer_param.outputs.handle_num; i++) {
        OH_AI_TensorHandle output = g_ai_infer_param.outputs.handle_list[i];
        if (output == NULL) {
            osal_printk("[ERROR] OH_AI_ModelGetOutputs failed\n");
            return MS_AI_INFER_STATUS_FAILED;
        }
        MS_AI_INFER_Status ret_dump = MS_AI_INFER_DumpOutput(output);
        if (ret_dump != MS_AI_INFER_STATUS_SUCCESS) {
            osal_printk("[ERROR] MS_AI_INFER_DumpOutput failed (%d)\n", ret_dump);
            return MS_AI_INFER_STATUS_FAILED;
        }
    }
    MS_AI_INFER_Status ret_dump = MS_AI_DUMP_Store();
    if (ret_dump != MS_AI_INFER_STATUS_SUCCESS) {
        osal_printk("[ERROR] MS_AI_DUMP_Store failed\n");
        return MS_AI_INFER_STATUS_FAILED;
    }
    return MS_AI_INFER_STATUS_SUCCESS;
}

/* WS63 profiling owns the same model as AT+AIINFER. A dedicated task keeps
 * the AT service responsive and gives each run its own stack/heap peaks. */
extern INT32 LOS_TaskMemInfoShow(VOID *pool, UINT32 task_id, VOID (*print)(const char *fmt, ...));
#pragma weak LOS_TaskMemInfoShow

#define HS_PERF_STACK_SIZE 0x4000
#define HS_PERF_PRIORITY ((osPriority_t)17)
#define HS_PERF_WARMUP_COUNT 20
#define HS_PERF_MEASURE_COUNT 50

/* Reserve the runtime for one AT operation, then release the mutex before
 * model calls or Flash I/O. A concurrent command cannot destroy in-use data. */
static bool ai_accuracy_begin(ai_runtime_state expected)
{
    if (!ai_lock()) {
        return false;
    }
    bool allowed = g_ai_state == expected;
    if (allowed) {
        g_ai_state = AI_ACCURACY_BUSY;
    }
    ai_unlock();
    return allowed;
}

static MS_AI_INFER_Status ai_accuracy_end(ai_runtime_state next, MS_AI_INFER_Status result)
{
    if (!ai_lock()) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    g_ai_state = next;
    ai_unlock();
    return result;
}

static ai_runtime_state ai_released_state(void)
{
    return g_ai_runtime_initialized ? AI_CLEANUP_FAILED : AI_IDLE;
}

MS_AI_INFER_Status MS_AI_Init(void)
{
    if (!ai_accuracy_begin(AI_IDLE)) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    MS_AI_INFER_Status ret = ai_runtime_init();
    return ai_accuracy_end(ret == MS_AI_INFER_STATUS_SUCCESS ? AI_ACCURACY : ai_released_state(), ret);
}

MS_AI_INFER_Status MS_AI_Infer(AI_File_Handle handle)
{
    if (!ai_accuracy_begin(AI_ACCURACY)) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    MS_AI_INFER_Status ret = ai_runtime_infer(handle);
    return ai_accuracy_end(AI_ACCURACY, ret);
}

MS_AI_INFER_Status MS_AI_Destroy(void)
{
    if (!ai_lock()) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    if (g_ai_state != AI_ACCURACY && g_ai_state != AI_CLEANUP_FAILED) {
        bool idle = g_ai_state == AI_IDLE;
        ai_unlock();
        return idle ? MS_AI_INFER_STATUS_SUCCESS : MS_AI_INFER_STATUS_FAILED;
    }
    g_ai_state = AI_ACCURACY_BUSY;
    ai_unlock();
    MS_AI_INFER_Status ret = ai_runtime_destroy();
    return ai_accuracy_end(ai_released_state(), ret);
}

bool hs_perf_request_accuracy_mode(void)
{
    if (!ai_lock()) {
        return false;
    }
    if (g_ai_state != AI_PERFORMANCE && g_ai_state != AI_STOPPING) {
        bool ready = g_ai_state == AI_IDLE || g_ai_state == AI_ACCURACY;
        ai_unlock();
        return ready;
    }
    g_ai_state = AI_STOPPING;
    ++g_perf_waiters;
    ai_unlock();

    /* Never sleep with the state lock held. DONE stays set until the next
     * reservation, even if the worker completes before this call waits. */
    uint32_t timeout = HS_PERF_STOP_TIMEOUT_SEC * osKernelGetTickFreq();
    uint32_t flags = osEventFlagsWait(g_perf_events, HS_PERF_DONE, osFlagsNoClear, timeout);
    if (!ai_lock()) {
        return false;
    }
    --g_perf_waiters;
    bool ready = (flags & osFlagsError) == 0 && (flags & HS_PERF_DONE) != 0 &&
        (g_ai_state == AI_IDLE || g_ai_state == AI_ACCURACY);
    ai_unlock();
    return ready;
}

static bool hs_perf_stopping(void)
{
    if (!ai_lock()) {
        return true;
    }
    bool stopping = g_ai_state != AI_PERFORMANCE;
    ai_unlock();
    return stopping;
}

static void hs_perf_finish(void)
{
    if (!ai_lock()) {
        osal_printk("[AI_MCU] Cannot release performance ownership\n");
        return;
    }
    g_ai_state = ai_released_state();
    /* Publish cleanup and notify under the same lock as the next start. */
    uint32_t flags = osEventFlagsSet(g_perf_events, HS_PERF_DONE);
    ai_unlock();
    if ((flags & osFlagsError) != 0) {
        osal_printk("[AI_MCU] Performance completion notification failed\n");
    }
}

struct hs_perf_ram_snapshot {
    const char *phase;
    UINT32 task_id;
    UINT32 task_heap_current;
    UINT32 task_heap_peak;
    UINT32 stack_reserved;
    UINT32 stack_current;
    UINT32 stack_peak;
};

static UINT32 g_hs_perf_task_heap_current;
static UINT32 g_hs_perf_task_heap_peak;
static UINT32 g_hs_perf_task_id;
static bool g_hs_perf_task_mem_captured;
static bool g_hs_perf_ram_window_valid;
static struct hs_perf_ram_snapshot g_hs_perf_ram_before;
static struct hs_perf_ram_snapshot g_hs_perf_ram_window;
static struct hs_perf_ram_snapshot g_hs_perf_ram_after;

static void hs_perf_task_mem_print(const char *fmt, ...)
{
    va_list args;
    unused(fmt);
    va_start(args, fmt);
    g_hs_perf_task_id = va_arg(args, UINT32);
    (void)va_arg(args, const char *);
    g_hs_perf_task_heap_current = va_arg(args, UINT32);
    g_hs_perf_task_heap_peak = va_arg(args, UINT32);
    g_hs_perf_task_mem_captured = true;
    va_end(args);
}

static bool hs_perf_capture_ram(struct hs_perf_ram_snapshot *snapshot, const char *phase)
{
    UINT32 task_id = LOS_CurTaskIDGet();
    TSK_INFO_S task = {0};
    bool stack_captured = false;

    *snapshot = (struct hs_perf_ram_snapshot){0};
    snapshot->phase = phase;
    snapshot->task_id = task_id;
    if (LOS_TaskInfoGet(task_id, &task) == LOS_OK) {
        snapshot->stack_reserved = task.uwStackSize;
        snapshot->stack_current = task.uwCurrUsed;
        snapshot->stack_peak = task.uwPeakUsed;
        stack_captured = true;
    }

    g_hs_perf_task_heap_current = 0;
    g_hs_perf_task_heap_peak = 0;
    g_hs_perf_task_id = 0;
    g_hs_perf_task_mem_captured = false;
    INT32 ret = LOS_TaskMemInfoShow(OS_SYS_MEM_ADDR, task_id, hs_perf_task_mem_print);
    if (ret == LOS_OK && g_hs_perf_task_mem_captured && g_hs_perf_task_id == task_id) {
        snapshot->task_heap_current = g_hs_perf_task_heap_current;
        snapshot->task_heap_peak = g_hs_perf_task_heap_peak;
        return stack_captured;
    }
    return false;
}

static void hs_perf_print_ram(const struct hs_perf_ram_snapshot *snapshot)
{
    osal_printk("[AI_MEM] phase=%s task=%u task_heap_current=%u task_heap_peak=%u "
        "stack_reserved=%u stack_current=%u stack_peak=%u\n",
        snapshot->phase, snapshot->task_id, snapshot->task_heap_current, snapshot->task_heap_peak,
        snapshot->stack_reserved, snapshot->stack_current, snapshot->stack_peak);
}

static UINT32 hs_perf_saturating_sub(UINT32 lhs, UINT32 rhs)
{
    return lhs >= rhs ? lhs - rhs : 0;
}

static MS_AI_INFER_Status hs_perf_measure(void)
{
    MS_AI_INFER_Status ret = hs_perf_prepare_inputs();
    if (ret != MS_AI_INFER_STATUS_SUCCESS) {
        return ret;
    }
    for (int i = 0; i < HS_PERF_WARMUP_COUNT; ++i) {
        if (hs_perf_stopping()) {
            return MS_AI_INFER_STATUS_FAILED;
        }
        osal_printk("[AI_MCU][WARMUP] BEGIN seq=%d\n", i + 1);
        uint64_t elapsed_us = 0;
        ret = hs_perf_predict(&elapsed_us);
        if (ret != MS_AI_INFER_STATUS_SUCCESS) {
            osal_printk("[AI_MCU] adaptor warmup predict failed (%d)\n", ret);
            return ret;
        }
        /* Keep watchdog servicing outside the timed interval. */
        (void)uapi_watchdog_kick();
        osal_printk("[AI_MCU][WARMUP] OK seq=%d\n", i + 1);
    }

    for (int i = 0; i < HS_PERF_MEASURE_COUNT; ++i) {
        if (hs_perf_stopping()) {
            return MS_AI_INFER_STATUS_FAILED;
        }
        uint64_t elapsed_us = 0;
        ret = hs_perf_predict(&elapsed_us);
        if (ret != MS_AI_INFER_STATUS_SUCCESS) {
            osal_printk("[AI_MCU] adaptor predict failed (%d)\n", ret);
            return ret;
        }
        osal_printk("[AI_MCU][PREDICT] OK seq=%d us=%llu\n", i + 1,
            (unsigned long long)elapsed_us);
        /* Keep watchdog servicing outside the adaptor's measured interval. */
        (void)uapi_watchdog_kick();
    }

    if (hs_perf_stopping()) {
        return MS_AI_INFER_STATUS_FAILED;
    }
    g_hs_perf_ram_window_valid = hs_perf_capture_ram(&g_hs_perf_ram_window,
        "after_20_warmup_50_predict");
    if (!g_hs_perf_ram_window_valid) {
        osal_printk("[AI_MCU] RAM window capture failed\n");
        return MS_AI_INFER_STATUS_FAILED;
    }

    /* Output validation remains outside the latency and RAM measurement window. */
    return hs_perf_validate_outputs();
}

static void hs_perf_task(void *arg)
{
    (void)arg;
    if (hs_perf_stopping()) {
        hs_perf_finish();
        return;
    }
    g_hs_perf_ram_window = (struct hs_perf_ram_snapshot){
        .phase = "after_20_warmup_50_predict"
    };
    g_hs_perf_ram_window_valid = false;

    bool before_valid = hs_perf_capture_ram(&g_hs_perf_ram_before, "before_model");
    osal_printk("[AI_MCU] RUNTIME_MEASUREMENT_BEGIN warmup=20 window=50\n");

    MS_AI_INFER_Status ret = ai_runtime_init();
    if (ret == MS_AI_INFER_STATUS_SUCCESS) {
        ret = hs_perf_measure();
        if (ai_runtime_destroy() != MS_AI_INFER_STATUS_SUCCESS) {
            ret = MS_AI_INFER_STATUS_FAILED;
        }
    }
    bool after_valid = hs_perf_capture_ram(&g_hs_perf_ram_after, "after_destroy");

    hs_perf_print_ram(&g_hs_perf_ram_before);
    hs_perf_print_ram(&g_hs_perf_ram_window);
    hs_perf_print_ram(&g_hs_perf_ram_after);

    UINT32 dynamic_heap_peak = hs_perf_saturating_sub(g_hs_perf_ram_window.task_heap_peak,
        g_hs_perf_ram_before.task_heap_current);
    UINT32 dynamic_stack_peak = hs_perf_saturating_sub(g_hs_perf_ram_window.stack_peak,
        g_hs_perf_ram_before.stack_peak);
    UINT32 retained_after_destroy = hs_perf_saturating_sub(g_hs_perf_ram_after.task_heap_current,
        g_hs_perf_ram_before.task_heap_current);
    UINT32 dynamic_ram_bytes = dynamic_heap_peak + dynamic_stack_peak;

    osal_printk("RAM_RESULT protocol=hs_perf_dynamic_heap_stack_v1 warmup=20 iters=50 "
        "task_heap_peak_delta=%u stack_peak_delta=%u dynamic_ram_bytes=%u "
        "retained_after_destroy=%u\n", dynamic_heap_peak, dynamic_stack_peak,
        dynamic_ram_bytes, retained_after_destroy);

    bool stopped = hs_perf_stopping();
    bool measurement_passed = ret == MS_AI_INFER_STATUS_SUCCESS && before_valid &&
        g_hs_perf_ram_window_valid && after_valid;
    osal_printk("[AI_MCU] API_RESULT: %s\n",
        stopped ? "STOPPED" : (measurement_passed ? "PASS" : "FAIL"));
    osal_printk("[AI_MCU] RUNTIME_MEASUREMENT_END\n");
    hs_perf_finish();
}

/* Called either by the single pre-scheduler boot hook or with g_ai_lock
 * held. Reserve before osThreadNew so a pending worker also owns the model. */
static bool hs_perf_start(void)
{
    if (LOS_TaskMemInfoShow == NULL) {
        osal_printk("[AI_MCU] Performance evaluation requires SDK >= 1.10.108\n");
        return false;
    }
    /* A new run must not clear DONE while a previous waiter is waking. */
    if (g_ai_state != AI_IDLE || g_perf_waiters != 0 || g_perf_events == NULL ||
        (osEventFlagsClear(g_perf_events, HS_PERF_DONE) & osFlagsError) != 0) {
        return false;
    }
    const osThreadAttr_t attr = {
        .name = "AI_MCU_Task",
        .attr_bits = osThreadDetached,
        .stack_size = HS_PERF_STACK_SIZE,
        .priority = HS_PERF_PRIORITY,
    };
    g_ai_state = AI_PERFORMANCE;
    if (osThreadNew(hs_perf_task, NULL, &attr) == NULL) {
        g_ai_state = AI_IDLE;
        osal_printk("[AI_MCU] Task Create Failed\n");
        return false;
    }
    return true;
}

bool MS_AI_StartPerformance(void)
{
    if (!ai_lock()) {
        return false;
    }
    bool started = hs_perf_start();
    ai_unlock();
    return started;
}

void MS_AI_PerformanceBoot(void)
{
    /* app_tasks_init runs before osKernelStart on WS63. Do not pend a mutex
     * here. Both objects live for the lifetime of the AT service. */
    if (g_ai_lock != NULL) {
        return;
    }
    g_ai_lock = osMutexNew(NULL);
    if (g_ai_lock == NULL) {
        osal_printk("[AI_MCU] Runtime mutex creation failed\n");
        return;
    }
    g_perf_events = osEventFlagsNew(NULL);
    if (g_perf_events == NULL) {
        osal_printk("[AI_MCU] Performance event creation failed; accuracy only\n");
        return;
    }
#ifdef HS_AI_PERF_AUTOSTART
    (void)hs_perf_start();
#endif
}
