cmake_minimum_required(VERSION 3.20)
project(NarakaMesh LANGUAGES C CXX)
add_executable(NarakaMesh NarakaMesh.cpp ufbx/ufbx.c)
target_compile_features(NarakaMesh PRIVATE cxx_std_17)
set_property(TARGET NarakaMesh PROPERTY MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
target_compile_definitions(NarakaMesh PRIVATE _CRT_SECURE_NO_WARNINGS)

