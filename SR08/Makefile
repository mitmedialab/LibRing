# SR08 ring (Dialog DA14585): the firmware and its Makefile are in firmware/projects/target_apps/
# ble_examples/prox_reporter (Dialog SDK 6). Every goal and variable is passed on, e.g.:
#   make                         build output.bin
#   make flash                   flash the nearest ring (SUOTA over BLE)
#   make flash LibRing_SR08_157  this ring
#   make flash_all / scan / images / clean
FW    := firmware/projects/target_apps/ble_examples/prox_reporter
GOALS := $(or $(MAKECMDGOALS),all)

.PHONY: $(GOALS)
$(firstword $(GOALS)):
	@$(MAKE) --no-print-directory -C $(FW) $(MAKECMDGOALS)
$(wordlist 2,$(words $(GOALS)),$(GOALS)):
	@:
