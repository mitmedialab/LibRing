# SR16 ring: stock firmware 2.5.5 + LibRing patch (stage 4 = + the app, app/main.c), flashed over BLE.
#   make                         build + verify (emulator gates)
#   make flash                   build, verify, flash (OTA, ~2 min), then start the app
#   make flash GIF=cat.gif       same, with the animation (tools/gif2ring.py; GIFFLAGS="--bits 4 ...")
#   make flash APP=app/examples/fluid.c   another app source instead of app/main.c
#   make start / make stop       app on / off over BLE (it keeps running after the disconnect)
#   make time                    set the ring clock
#   make scan                    list the rings around (name, address, signal)
#   make map                     what fills the firmware image (ASCII bars, free space)
#   make noanim                  back to the built-in demo (empty anim.h)
#   make info / diag / battery   OTA boot record / LibRing diagnostics / battery (read-only)
#   make flash-stock             back to the vendor firmware
MODEL    := SR16
RING     ?= 38:00:00:00:B7:A2
STAGE    ?= 4
VER      := 2.5.5
MAX_SIZE := 0x30000
STOCK    := stock_fw/SR16_30380000_V2.5.5.bin
BIN       = patch/build/sr16_libring_255_s$(STAGE).bin
GIF      ?=
GIFFLAGS ?=
APP      ?= app/main.c
BUILD_ARGS  = --app $(abspath $(APP))
BUILD_DEPS := anim

all: build

include ../shared/pixart/pixart.mk

define AFTER_FLASH
	@echo "== ring reboots (10 s), then app on"
	sleep 10
	$(MAKE) --no-print-directory start || { sleep 5; $(MAKE) --no-print-directory start; }
endef

.PHONY: all anim start stop time map noanim

# GIF given: always convert it (a file-date rule kept an older anim.h when the GIF was older).
# No GIF: keep the current anim.h (make noanim empties it).
anim:
ifneq ($(GIF),)
	@echo "== GIF -> app/anim.h: $(GIF)"
	python3 tools/gif2ring.py $(GIF) $(GIFFLAGS)
else
	@echo "== animation: $$(grep -m1 -o 'from [^:]*' app/anim.h || echo 'anim.h as is') (GIF=... to change)"
endif

map:
	$(PY) tools/memmap.py --app $(abspath $(APP))

start: $(ATT)
	$(LIBRING) app $(RING) on
	$(LIBRING) time $(RING) || echo "clock not set: make time"   # a reboot resets the ring clock

time: $(ATT)
	$(LIBRING) time $(RING)

stop: $(ATT)
	$(LIBRING) app $(RING) off

noanim:
	python3 tools/gif2ring.py --empty
