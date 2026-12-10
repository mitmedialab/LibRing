# SY01 ring: stock firmware 2.1.4 + LibRing patch (stages 1-3; the display stays with the stock code), flashed over BLE.
#   make                         build + verify (emulator gates)
#   make flash                   build, verify, flash (OTA)
#   make flash STAGE=2           another stage (1: service + battery, 2: + accelerometer, 3: + PPG)
#   make scan                    list the rings around (name, address, signal)
#   make info / diag / battery   OTA boot record / LibRing diagnostics / battery (read-only)
#   make flash-stock             back to the vendor firmware
MODEL    := SY01
RING     ?= 30:33:00:00:20:F3
STAGE    ?= 3
VER      := 2.1.4
MAX_SIZE := 0x2F000
STOCK    := stock_fw/PR07V21_SY01_30330000_V2.1.4_HBAT_20250807.bin
BIN       = patch/build/sy01_libring_214_s$(STAGE).bin

all: build
.PHONY: all

include ../shared/pixart/pixart.mk
