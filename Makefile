# Each target calls the matching script and returns its exit code.
# SCRIPTS can be overridden (tests point it at stub scripts). ARGS is passed through, e.g. make reset ARGS=--yes.
SCRIPTS ?= $(CURDIR)/scripts
ARGS ?=

.PHONY: setup up rehearsal down status test reset worker-start worker-stop worker-crash

setup:
	@$(SCRIPTS)/setup.sh $(ARGS)

up:
	@$(SCRIPTS)/start.sh --live $(ARGS)

rehearsal:
	@$(SCRIPTS)/start.sh --rehearsal $(ARGS)

down:
	@$(SCRIPTS)/stop.sh $(ARGS)

status:
	@$(SCRIPTS)/status.sh $(ARGS)

test:
	@$(SCRIPTS)/test.sh $(ARGS)

reset:
	@$(SCRIPTS)/reset.sh $(ARGS)

worker-start:
	@$(SCRIPTS)/worker-start.sh $(ARGS)

worker-stop:
	@$(SCRIPTS)/worker-stop.sh $(ARGS)

worker-crash:
	@$(SCRIPTS)/worker-crash.sh $(ARGS)
