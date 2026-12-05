.PHONY: dev dev-server dev-web test build check-antd

GO ?= go
PNPM ?= pnpm

dev:
	$(MAKE) -j2 dev-server dev-web

dev-server:
	cd apps/server && PORT=8080 $(GO) run ./cmd/server

dev-web:
	$(PNPM) dev:web

test:
	cd apps/server && $(GO) test ./...

build:
	cd apps/server && $(GO) build -o /dev/null ./cmd/server
	$(PNPM) build:web

check-antd:
	@output="$$( $(PNPM) why antd -r 2>&1 )"; \
	printf '%s\n' "$$output"; \
	if printf '%s\n' "$$output" | grep -E 'antd@' >/dev/null; then \
		echo "antd is present in the frontend dependency tree"; \
		exit 1; \
	fi
