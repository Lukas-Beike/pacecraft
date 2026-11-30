# Phone coaching session: a headless Claude Code CLI that reaches Pacecraft
# over MCP only (#4389). Built locally from the repository root; CI never
# builds or publishes it. See docs/setup.md, "Coaching from the phone".
FROM node:22-bookworm-slim

# The Claude Code version you verified; the build stops without one.
ARG CLAUDE_CODE_VERSION
RUN test -n "$CLAUDE_CODE_VERSION" \
    && apt-get update \
    && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && useradd --create-home --uid 10001 coach

COPY scripts/pacecraft_mcp_bridge.py /opt/pacecraft/pacecraft_mcp_bridge.py
COPY docs/examples/coach-container/coach/ /home/coach/pacecraft-coach/
RUN chmod -R a+rX,go-w /opt/pacecraft /home/coach/pacecraft-coach

USER coach
# The login, the Claude Code state and the MCP token live in the one volume.
ENV CLAUDE_CONFIG_DIR=/home/coach/.claude
WORKDIR /home/coach/pacecraft-coach
ENTRYPOINT ["claude"]
CMD ["remote-control"]
