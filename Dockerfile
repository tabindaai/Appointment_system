FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

# company_db is a sibling package (../db). Build with the repo root as context:
#   docker build -f mcp-tools/Dockerfile -t dental-clinic-mcp .
COPY db /srv/db
COPY mcp-tools/README.md /srv/mcp-tools/apps/mcp/README.md
COPY mcp-tools/apps/mcp/pyproject.toml /srv/mcp-tools/apps/mcp/pyproject.toml
COPY mcp-tools/apps/mcp/src /srv/mcp-tools/apps/mcp/src

RUN pip install --no-cache-dir --upgrade pip \
  && pip install --no-cache-dir --no-deps /srv/db \
  && pip install --no-cache-dir "/srv/mcp-tools/apps/mcp[db]"

WORKDIR /srv/mcp-tools/apps/mcp
RUN useradd -r -u 10001 app && chown -R app /srv
USER app
EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/health').status==200 else 1)"

# Single worker: FastMCP StreamableHTTPSessionManager stores active MCP sessions in memory.
CMD ["sh", "-c", "exec uvicorn dental_mcp.app.server:app --host 0.0.0.0 --port ${MCP_SERVER_PORT:-8001} --no-server-header --timeout-keep-alive 5 --timeout-graceful-shutdown 20"]
