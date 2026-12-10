# Shared make rules of the PixArt PAR2860 rings (SR16, SY01): stock firmware + LibRing patch,
# built by patch/build.py (with the emulator gates) and flashed over BLE (tools/ota.py).
#
# A ring Makefile sets these, then includes this file:
#   MODEL       SR16 / SY01 (tools/libring.py --model)
#   RING        BLE address of the ring (make flash RING=AA:BB:...)
#   STAGE       patch stage (build.py --stage)
#   BIN         the image build.py writes for that stage
#   STOCK       the stock image (make flash-stock: back to the vendor firmware)
#   VER         stock version written to the boot record (ota.py --ver)
#   MAX_SIZE    largest image the ring takes (ota.py --max-size)
#   BUILD_ARGS  more build.py arguments; BUILD_DEPS: targets to make before the build
#   AFTER_FLASH commands run after a successful flash
#
# Targets: build, flash, flash-stock, scan, info, diag, battery, att (the BLE helper, built when missing)

PIXART  := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PY      ?= $(HOME)/miniconda/envs/sy01-patch/bin/python
ATT     := $(PIXART)/tools/att
OTA     := python3 $(PIXART)/tools/ota.py
LIBRING := python3 $(PIXART)/tools/libring.py --model $(MODEL)

.PHONY: build flash flash-stock scan info diag battery att

build: $(BUILD_DEPS)
	@echo "== build + emulator checks: $(MODEL) stage $(STAGE)"
	cd patch && $(PY) build.py --stage $(STAGE) $(BUILD_ARGS)

# The OTA needs the ring free (a web app connected to it blocks the update). A failed attempt
# writes nothing before its final commit: a BLE scan, then a retry.
define OTA_FLASH
	@if bluetoothctl devices Connected | grep -qi "$(RING)"; then \
	    echo "ring connected (web app?): disconnect it first"; exit 1; fi
	@echo "== flash $(1) over BLE to $(RING) (~2 min)"
	@for t in 1 2 3; do \
	    $(OTA) flash $(1) $(RING) --yes --ver $(VER) --max-size $(MAX_SIZE) --fast && exit 0; \
	    echo "== flash attempt $$t failed (nothing written before the commit): BLE scan, retry"; \
	    bluetoothctl --timeout 8 scan on >/dev/null 2>&1; \
	done; exit 1
endef

flash: build $(ATT)
	$(call OTA_FLASH,$(BIN))
	$(AFTER_FLASH)

flash-stock: $(ATT)
	$(call OTA_FLASH,$(STOCK))

scan:
	$(OTA) scan

info: $(ATT)
	$(OTA) info $(RING)

diag: $(ATT)
	$(LIBRING) diag $(RING)

battery: $(ATT)
	$(LIBRING) battery $(RING)

att: $(ATT)
$(ATT): $(PIXART)/tools/att.c
	gcc -O2 -o $@ $< -lbluetooth
