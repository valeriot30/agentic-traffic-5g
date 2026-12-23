# SPDX-License-Identifier: LicenseRef-CSSL-1.0

cmake_minimum_required(VERSION 3.10)

add_subdirectory(MESSAGES)

set(MAC_KPM_SM_SOURCES
    mac_kpm_sm.c
    mac_kpm_enc.c
    ran_func_mac_kpm_stub.c
)

add_library(mac_kpm_sm STATIC ${MAC_KPM_SM_SOURCES})

target_include_directories(mac_kpm_sm PUBLIC ${CLIBE3_INCLUDE_DIRS})

target_link_libraries(mac_kpm_sm e3ap)
target_link_directories(mac_kpm_sm PRIVATE ${CLIBE3_LIBRARY_DIRS})
target_link_libraries(mac_kpm_sm
    pthread
    LOG
)

target_include_directories(mac_kpm_sm PUBLIC ${MAC_KPM_SM_ASN1_INCLUDE_DIR})
target_link_libraries(mac_kpm_sm ${MAC_KPM_SM_ASN1_LIB})
add_dependencies(mac_kpm_sm ${MAC_KPM_SM_ASN1_LIB})

pkg_check_modules(JSON_C json-c)
if(JSON_C_FOUND)
  target_include_directories(mac_kpm_sm PUBLIC ${JSON_C_INCLUDE_DIRS})
  target_link_libraries(mac_kpm_sm ${JSON_C_LIBRARIES})
  target_compile_definitions(mac_kpm_sm PRIVATE E3_SM_HAVE_JSON)
else()
  message(WARNING "json-c not found: the MAC-KPM SM will not support the 'json' encoding")
endif()

if(MAC_KPM_SM_HAVE_PROTOBUF)
  target_include_directories(mac_kpm_sm PUBLIC ${CMAKE_CURRENT_BINARY_DIR}/MESSAGES ${PROTOBUFC_INCLUDE_DIRS})
  target_link_libraries(mac_kpm_sm mac_kpm_sm_pb)
  target_compile_definitions(mac_kpm_sm PRIVATE E3_SM_HAVE_PROTOBUF)
endif()

set(MAC_KPM_SM_LIBRARY mac_kpm_sm PARENT_SCOPE)
