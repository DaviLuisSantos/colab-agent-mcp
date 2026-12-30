FROM python:3.13.18-slim-trixie AS runtime
LABEL io.modelcontextprotocol.server.name="io.github.DaviLuisSantos/colab-agent-mcp" \
      org.opencontainers.image.source="https://github.com/DaviLuisSantos/colab-agent-mcp" \
      org.opencontainers.image.description="Self-hosted, headless MCP server for Google Colab GPUs and notebooks" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
RUN useradd -u 1000 -m app
WORKDIR /app
COPY requirements.txt requirements-colab.txt ./
# The Colab CLI gets its own virtualenv, so its dependencies never mix with the server's.
RUN python -m venv /opt/colab && /opt/colab/bin/pip install --no-cache-dir -r requirements-colab.txt \
 && pip install --no-cache-dir -r requirements.txt \
 && printf '#!/bin/sh\nexec python -m colab_agent_mcp.setup "$@"\n' > /usr/local/bin/colab-agent && chmod +x /usr/local/bin/colab-agent
COPY colab_agent_mcp/ ./colab_agent_mcp/
USER 1000:1000
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["python", "-m", "colab_agent_mcp.server"]

FROM runtime AS test
USER root
RUN pip install --no-cache-dir pytest==9.2.0
COPY tests/ ./tests/
USER 1000:1000
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
