# Each target calls the matching script and returns its exit code.
SCRIPTS := $(CURDIR)/scripts

.PHONY: setup

setup:
	@$(SCRIPTS)/setup.sh
