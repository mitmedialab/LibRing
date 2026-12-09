# SR16 app: build the ring firmware (stage 4 = LibRing + app/main.c) and flash it over BLE.
#   make                         build + verify (emulator gates)
#   make flash                   build, verify, flash (OTA, ~2.5 min), then start the app
#   make flash GIF=cat.gif       same, with the animation (tools/gif2ring.py; GIFFLAGS="--bits 4 ...")
#   make start / make stop       app on / off over BLE (it also stops at disconnect)
#   make noanim                  back to the built-in demo (empty anim.h)
RING     ?= 38:00:00:00:B7:A2
PY       ?= $(HOME)/miniconda/envs/sy01-patch/bin/python
GIF      ?=
GIFFLAGS ?=
BIN      := ../patch/build/sr16_libring_255_s4.bin

.PHONY: all build flash start stop noanim
all: build

anim.h: $(GIF)
	$(if $(GIF),python3 ../tools/gif2ring.py $(GIF) $(GIFFLAGS),@true)

build: anim.h
	cd ../patch && $(PY) build.py --stage 4

flash: build
	@if bluetoothctl devices Connected | grep -qi "$(RING)"; then \
	    echo "ring connected (web app?): disconnect it first"; exit 1; fi
	python3 ../../SY01/tools/sy01_ota.py flash $(BIN) $(RING) --yes --ver 2.5.5 --max-size 0x30000
	sleep 10
	$(MAKE) start

start:
	python3 ../tools/sr16_libring.py app $(RING) on

stop:
	python3 ../tools/sr16_libring.py app $(RING) off

noanim:
	python3 ../tools/gif2ring.py --empty
