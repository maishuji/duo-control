SHELL := /bin/bash
GUI_CARGO ?= $(if $(wildcard $(HOME)/.cargo/bin/cargo),$(HOME)/.cargo/bin/cargo,cargo)
CARGO ?= $(GUI_CARGO)
PREFIX ?= $(HOME)/.local
DESTDIR ?=
CARGO_TARGET_DIR ?= target

APP_ID := io.github.duo_control.DuoControl.Alpha
BIN := $(PREFIX)/bin/duo-control-alpha
DESKTOP := $(PREFIX)/share/applications/$(APP_ID).desktop
ICON := $(PREFIX)/share/icons/hicolor/scalable/apps/$(APP_ID).svg
ALPHA := --locked --features desktop-alpha
GUI := --bin duo-control-gui

.PHONY: help run build install uninstall test lint fmt clean gui gui-poc
help:
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-12s %s\n", $$1, $$2}' Makefile

run: ## Run the alpha from source
	"$(CARGO)" run $(ALPHA) $(GUI)

build: ## Build the optimized alpha
	DUO_KSCREEN_DOCTOR_PATH=/usr/bin/kscreen-doctor DUO_SETSID_PATH=/usr/bin/setsid \
		"$(CARGO)" build $(ALPHA) --features packaged-display-writes $(GUI) --release --target-dir "$(CARGO_TARGET_DIR)"

install: build ## Install the alpha, desktop launcher and icon under ~/.local
	install -Dm755 "$(CARGO_TARGET_DIR)/release/duo-control-gui" "$(DESTDIR)$(BIN)"
	install -Dm644 packaging/io.github.duo_control.DuoControl.svg "$(DESTDIR)$(ICON)"
	awk -v bin="$(BIN)" '/^Exec=/ { $$0 = "Exec=\"" bin "\"" } 1' packaging/$(APP_ID).desktop.in > "$(CARGO_TARGET_DIR)/$(APP_ID).desktop"
	install -Dm644 "$(CARGO_TARGET_DIR)/$(APP_ID).desktop" "$(DESTDIR)$(DESKTOP)"

uninstall: ## Remove the alpha but keep user preferences
	rm -f -- "$(DESTDIR)$(DESKTOP)" "$(DESTDIR)$(ICON)" "$(DESTDIR)$(BIN)"

test: ## Run unit and integration tests with alpha features
	"$(CARGO)" test $(ALPHA) --tests

.PHONY: test-install
test-install: build ## Test install, upgrade and removal in a temporary directory
	python3 tests/alpha_install.py "$(CARGO_TARGET_DIR)"

lint: ## Check the alpha with Clippy
	"$(CARGO)" clippy $(ALPHA) --lib --bins

fmt: ## Format Rust sources
	"$(CARGO)" fmt

clean: ## Remove Cargo build artifacts
	"$(CARGO)" clean

gui: ## Run the read-only inspection GUI
	"$(CARGO)" run --locked --features gui $(GUI)

# Compatibility with existing development guides and packaging workflows.
gui-poc: run
.PHONY: keyboard-status gui-keyboard gui-timed gui-smoke gui-deb gui-installed-smoke numberpad-contract-smoke
keyboard-status:
	"$(CARGO)" run --locked --bin duo-control -- status

gui-keyboard:
	"$(CARGO)" run --locked --features gui,experimental-writes $(GUI)

gui-timed:
	"$(CARGO)" run --locked --features gui,experimental-display-writes $(GUI)

gui-smoke:
	python3 tests/gui_numberpad_smoke.py --cargo "$(CARGO)"

numberpad-contract-smoke:
	/usr/bin/python3 -B tests/numberpad_control_bus_smoke.py

gui-installed-smoke:
	python3 -B tests/gui_installed_container_smoke.py

gui-deb:
	CARGO_BIN="$(CARGO)" python3 packaging/build-gui-deb.py
