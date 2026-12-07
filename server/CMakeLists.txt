cmake_minimum_required(VERSION 3.16)
project(lon_server CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE RelWithDebInfo)
endif()
add_compile_options(-Wall -Wextra)

# MariaDB Connector/C (Debian: libmariadb-dev)
find_package(PkgConfig REQUIRED)
pkg_check_modules(MARIADB REQUIRED IMPORTED_TARGET libmariadb)
# OpenSSL for TLS (Debian: libssl-dev)
find_package(OpenSSL REQUIRED)

add_library(lonwire STATIC src/wire.cpp src/log.cpp)
target_include_directories(lonwire PUBLIC src)

add_executable(lon_server src/main.cpp src/server.cpp src/games.cpp src/products.cpp src/tourney.cpp src/net.cpp src/db.cpp src/json.cpp)
target_link_libraries(lon_server PRIVATE lonwire PkgConfig::MARIADB OpenSSL::SSL OpenSSL::Crypto)
target_compile_definitions(lon_server PRIVATE LON_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}")

# Wire-format check against tools/lonproto.py (byte for byte).
enable_testing()
add_executable(wire_test tests/wire_test.cpp)
target_link_libraries(wire_test PRIVATE lonwire)
find_package(Python3 COMPONENTS Interpreter)
if(Python3_FOUND)
  add_test(NAME wire_vs_lonproto
           COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tests/wire_check.py $<TARGET_FILE:wire_test>)
endif()
