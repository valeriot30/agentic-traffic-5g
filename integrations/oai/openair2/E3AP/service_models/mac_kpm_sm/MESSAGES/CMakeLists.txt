# SPDX-License-Identifier: LicenseRef-CSSL-1.0

set(MAC_KPM_SM_VERSION 1 0 0)
make_version(MAC_KPM_SM_cc ${MAC_KPM_SM_VERSION})
string(REPLACE ";" "." MAC_KPM_SM_RELEASE "${MAC_KPM_SM_VERSION}")

if(MAC_KPM_SM_RELEASE VERSION_EQUAL "1.0.0")
  include(ASN1/V1/e3sm_mac_kpm.cmake)
else()
  message(FATAL_ERROR "unknown MAC_KPM_SM_RELEASE ${MAC_KPM_SM_RELEASE}")
endif()

message(STATUS "Selected MAC_KPM_SM_VERSION: ${MAC_KPM_SM_RELEASE}")
run_asn1c(${CMAKE_CURRENT_SOURCE_DIR}/${MAC_KPM_SM_GRAMMAR}
          "E3SM_"
          OUTPUT ${mac_kpm_sm_source} ${mac_kpm_sm_headers}
          OPTIONS -pdu=all -gen-APER -gen-UPER -no-gen-JER -no-gen-BER -no-gen-OER -fno-include-deps -fcompound-names -findirect-choice -no-gen-example
          COMMENT "MAC-KPM SM source files"
)

add_library(mac_kpm_sm_asn1 ${mac_kpm_sm_source})
target_include_directories(mac_kpm_sm_asn1 PUBLIC "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_options(mac_kpm_sm_asn1 PRIVATE -DASN_DISABLE_OER_SUPPORT -w)

set(MAC_KPM_SM_ASN1_LIB mac_kpm_sm_asn1 PARENT_SCOPE)
set(MAC_KPM_SM_ASN1_INCLUDE_DIR "${CMAKE_CURRENT_BINARY_DIR}" PARENT_SCOPE)

# Protobuf-c payload codec (optional; the first-class 'protobuf' encoding).
pkg_check_modules(PROTOBUFC libprotobuf-c)
find_program(PROTOC_C_EXECUTABLE protoc-c)
if(PROTOBUFC_FOUND AND PROTOC_C_EXECUTABLE)
  set(MAC_KPM_PROTO ${CMAKE_CURRENT_SOURCE_DIR}/PROTO/V1/e3sm_mac_kpm.proto)
  set(MAC_KPM_PB_C ${CMAKE_CURRENT_BINARY_DIR}/e3sm_mac_kpm.pb-c.c)
  set(MAC_KPM_PB_H ${CMAKE_CURRENT_BINARY_DIR}/e3sm_mac_kpm.pb-c.h)
  add_custom_command(
    OUTPUT ${MAC_KPM_PB_C} ${MAC_KPM_PB_H}
    COMMAND ${PROTOC_C_EXECUTABLE} --c_out=${CMAKE_CURRENT_BINARY_DIR}
            --proto_path=${CMAKE_CURRENT_SOURCE_DIR}/PROTO/V1 ${MAC_KPM_PROTO}
    DEPENDS ${MAC_KPM_PROTO}
    COMMENT "protoc-c: MAC-KPM SM protobuf"
  )
  add_library(mac_kpm_sm_pb STATIC ${MAC_KPM_PB_C})
  target_include_directories(mac_kpm_sm_pb PUBLIC "${CMAKE_CURRENT_BINARY_DIR}" ${PROTOBUFC_INCLUDE_DIRS})
  target_link_libraries(mac_kpm_sm_pb ${PROTOBUFC_LIBRARIES})
  target_compile_options(mac_kpm_sm_pb PRIVATE -w)
  set(MAC_KPM_SM_PB_LIB mac_kpm_sm_pb PARENT_SCOPE)
  set(MAC_KPM_SM_HAVE_PROTOBUF ON PARENT_SCOPE)
  set(PROTOBUFC_INCLUDE_DIRS "${PROTOBUFC_INCLUDE_DIRS}" PARENT_SCOPE)
else()
  message(WARNING "libprotobuf-c/protoc-c not found: MAC-KPM SM 'protobuf' encoding unavailable")
  set(MAC_KPM_SM_HAVE_PROTOBUF OFF PARENT_SCOPE)
endif()
