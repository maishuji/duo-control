SHELL := /bin/bash
GUI_CARGO ?= $(HOME)/.cargo/bin/cargo
.PHONY: help clean build lint fmt keyboard-status gui gui-keyboard gui-timed gui-smoke gui-deb gui-installed-smoke numberpad-contract-smoke

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}'

clean: ## Clean the project using cargo
	cargo clean

build: ## Build the project using cargo
	cargo build

lint: ## Lint the project using cargo
	@rustup component add clippy 2> /dev/null
	cargo clippy

fmt: ## Format the project using cargo
	@rustup component add rustfmt 2> /dev/null
	cargo fmt

keyboard-status: ## Show read-only keyboard backlight status
	cargo run --locked -- status

gui: ## Launch the read-only GTK desktop prototype
	$(GUI_CARGO) run --locked --features gui --bin duo-control-gui

gui-smoke: ## Test read-only NumberPad UI on X11 using private D-Bus/AT-SPI fixtures
	python3 tests/gui_numberpad_smoke.py --cargo "$(GUI_CARGO)"

numberpad-contract-smoke: ## Test draft NumberPad commands on a private bus (fake backend only)
	/usr/bin/python3 -B tests/numberpad_control_bus_smoke.py

gui-installed-smoke: ## Test the existing GUI package in disposable Debian/Xvfb (Docker, network)
	python3 -B tests/gui_installed_container_smoke.py

gui-deb: ## Build the separate read-only GUI Debian package (native Debian amd64)
	CARGO_BIN="$(GUI_CARGO)" python3 packaging/build-gui-deb.py

gui-keyboard: ## Opt-in keyboard GUI (live writes require per-action confirmation and approval)
	$(GUI_CARGO) run --locked --features gui,experimental-writes --bin duo-control-gui

gui-timed: ## Experimental X11 timed-off GUI (live action needs separate approval)
	$(GUI_CARGO) run --locked --features gui,experimental-display-writes --bin duo-control-gui
