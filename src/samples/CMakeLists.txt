# In a Studio build the CPU adaptor owns the runtime. The standalone
# LeNet demo must not start its second model on the same Micro runtime.
if("ai_at" IN_LIST TARGET_COMPONENT AND "ai_adaptor_cpu" IN_LIST TARGET_COMPONENT AND
   EXISTS "${ROOT_DIR}/middleware/utils/ai_mcu/micro_gen")
    return()
endif()

set(PUBLIC_HEADER_LIST
    ${CMAKE_CURRENT_SOURCE_DIR}
    "${ROOT_DIR}/include/middleware/utils"
    "${ROOT_DIR}/middleware/utils"
)

set(SOURCES_LIST
    ${CMAKE_CURRENT_SOURCE_DIR}/oh/lenet5/src/ai_main.c
)

set(LIBS
    PARENT_SCOPE
)

set(SOURCES "${SOURCES_LIST}" PARENT_SCOPE)
set(PUBLIC_HEADER "${PUBLIC_HEADER_LIST}" PARENT_SCOPE)
