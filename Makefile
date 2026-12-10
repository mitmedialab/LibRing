# LibRing: one entry point for every ring. Each ring folder has its own Makefile;
# "make <ring> <goals>" runs those goals there (variables are passed on too):
#   make sr08 flash LibRing_SR08_157   SR08 (Dialog DA14585, our own firmware): see SR08/Makefile
#   make sr16 flash GIF=cat.gif        SR16 (PixArt PAR2860, patched stock firmware): see SR16/Makefile
#   make sy01 diag                     SY01 (PixArt PAR2860, patched stock firmware): see SY01/Makefile
#   make all                           build every ring's firmware (PixArt: + emulator checks)
#   make scan                          list the rings around (SR08: SUOTA scan, then PixArt rings)
RINGS := sr08 sr16 sy01 SR08 SR16 SY01
FIRST := $(firstword $(MAKECMDGOALS))

.DEFAULT_GOAL := help
.PHONY: help all scan

ifneq ($(filter $(FIRST),$(RINGS)),)
REST := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
.PHONY: $(FIRST) $(REST)
$(FIRST):
	@$(MAKE) --no-print-directory -C $(shell echo $(FIRST) | tr a-z A-Z) $(REST)
$(REST):
	@:
else
help:
	@sed -n '1,/^RINGS/p' Makefile | grep '^#' | cut -c3-

all:
	$(MAKE) -C SR08
	$(MAKE) -C SR16 build
	$(MAKE) -C SY01 build

scan:
	$(MAKE) -C SR08 scan
	$(MAKE) -C SR16 scan
endif
