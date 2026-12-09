# SR16 app: build the ring firmware (stage 4 = LibRing + app/main.c) and flash it over BLE.
#   make                         build + verify (emulator gates)
#   make flash                   build, verify, flash (OTA, ~2.5 min), then start the app
#   make flash GIF=cat.gif       same, with the animation (tools/gif2ring.py; GIFFLAGS="--bits 4 ...")
#   make flash APP=examples/fluid.c   another app source instead of main.c
#   make start / make stop       app on / off over BLE (it keeps running after the disconnect)
#   make scan                    list the rings around (name, address, signal)
#   make map                     what fills the firmware image (ASCII bars, free space)
#   make noanim                  back to the built-in demo (empty anim.h)
RING     ?= 38:00:00:00:B7:A2
PY       ?= $(HOME)/miniconda/envs/sy01-patch/bin/python
GIF      ?=
GIFFLAGS ?=
APP      ?= main.c
BIN      := ../patch/build/sr16_libring_255_s4.bin

.PHONY: all build flash start stop time noanim scan anim map
all: build

# GIF given: always convert it (a file-date rule kept an older anim.h when the GIF was older).
# No GIF: keep the current anim.h (make noanim empties it).
anim:
ifneq ($(GIF),)
	@echo "== 1/4 GIF -> anim.h: $(GIF)"
	python3 ../tools/gif2ring.py $(GIF) $(GIFFLAGS)
else
	@echo "== 1/4 animation: $$(grep -m1 -o 'from [^:]*' anim.h || echo 'anim.h as is') (GIF=... to change)"
endif

build: anim
	@echo "== 2/4 build + emulator checks (app: $(APP))"
	cd ../patch && $(PY) build.py --stage 4 --app $(abspath $(APP))

flash: build
	@if bluetoothctl devices Connected | grep -qi "$(RING)"; then \
	    echo "ring connected (web app?): disconnect it first"; exit 1; fi
	@echo "== 3/4 flash over BLE to $(RING) (~2.5 min)"
	@for t in 1 2 3; do \
	    python3 ../../SY01/tools/sy01_ota.py flash $(BIN) $(RING) --yes --ver 2.5.5 --max-size 0x30000 --fast \
	        && exit 0; \
	    echo "== flash attempt $$t failed (nothing written before the commit): BLE scan, retry"; \
	    bluetoothctl --timeout 8 scan on >/dev/null 2>&1; \
	done; exit 1
	@echo "== 4/4 ring reboots (10 s), then app on"
	sleep 10
	$(MAKE) --no-print-directory start || { sleep 5; $(MAKE) --no-print-directory start; }

scan:
	python3 ../../SY01/tools/sy01_ota.py scan

map:
	$(PY) ../tools/memmap.py --app $(abspath $(APP))

start:
	python3 ../tools/sr16_libring.py app $(RING) on
	python3 ../tools/sr16_libring.py time $(RING) || echo "clock not set: make time"   # a reboot resets the ring clock

time:
	python3 ../tools/sr16_libring.py time $(RING)

stop:
	python3 ../tools/sr16_libring.py app $(RING) off

noanim:
	python3 ../tools/gif2ring.py --empty
