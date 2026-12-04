.PHONY: install backend frontend test-backend scenario-r15

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test-backend:
	cd backend && .venv/bin/python -m pytest tests/ -q

# 先启动 backend（make backend），再运行 R15 端到端 HTTP 验收脚本。
scenario-r15:
	cd backend && .venv/bin/python scripts/scenario_r15_http.py
