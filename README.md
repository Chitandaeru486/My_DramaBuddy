# AI 漫剧创作助手（AI Comic Studio）

面向个人与普通注册用户的动态有声漫剧创作平台，采用「左侧结构化工作台 + 右侧 AI Agent 副驾驶」混合架构，支持一部剧多集连载、跨项目资产复用、BYOK 密钥加密管理、分镜抽卡全版本留档与生产级可靠性防线。

## 本地快速启动（Windows）

### 1. 准备环境变量
```powershell
Copy-Item .env.example .env
```

### 2. 启动 PostgreSQL 16 + Redis 7
```powershell
docker compose up -d
```

### 3. 安装后端依赖并执行数据库迁移
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
alembic upgrade head
```

### 4. 启动 FastAPI 后端（支持热重载）
```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
访问接口文档：`http://127.0.0.1:8000/docs`

### 5. 启动 Celery Worker 与租约巡检 Beat（Windows 推荐 threads 池）
```powershell
# 终端 A：异步多模态 Worker
celery -A app.workers.celery_app worker --pool=threads --concurrency=4 -l info

# 终端 B：租约过期巡检 Reaper（每 30s 回收孤儿任务）
celery -A app.workers.celery_app beat -l info
```

### 6. 启动 Next.js 混合工作台前端
```powershell
cd frontend
Copy-Item .env.local.example .env.local
pnpm install
pnpm dev
```
访问混合工作台：`http://127.0.0.1:3000`

### 7. 运行自动化测试与前端类型/构建检查
```powershell
# 后端全量测试（Phase 1–3）
cd backend
pytest -v

# 前端类型检查与生产构建
cd ..\frontend
pnpm lint
pnpm build
```
