FROM ubuntu:24.04

# A virtual screen (tigervnc), a viewer you can open in a web browser (novnc), and Python.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates tzdata iptables python3 python3-venv \
      tigervnc-standalone-server tigervnc-tools openbox novnc websockify \
 && rm -rf /var/lib/apt/lists/*

COPY --from=node:22-bookworm-slim /usr/local/ /usr/local/

# Make the browser window fill the virtual screen.
RUN sed -i 's|</applications>|<application class="*" type="normal"><maximized>yes</maximized></application></applications>|' \
      /etc/xdg/openbox/rc.xml \
 && grep -q '<maximized>yes' /etc/xdg/openbox/rc.xml

RUN (userdel -r ubuntu 2>/dev/null || true) && useradd --create-home --uid 1000 agent

WORKDIR /app
RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir claude-agent-sdk==0.2.204 pypdf==7.4.2

# The browser tool and the exact browser version it expects.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN echo '{"private": true}' > package.json \
 && npm install --no-audit --no-fund --save-exact @playwright/mcp@0.0.88 \
 && npx playwright install --with-deps chromium \
 && npm cache clean --force && rm -rf /var/lib/apt/lists/*

# Pages the browser may never open: this container, your cloud provider's
# secret-handing address, and files on disk.
COPY browser-policy.json /etc/chromium/policies/managed/agent.json
COPY browser-policy.json /etc/opt/chrome/policies/managed/agent.json
COPY browser-policy.json /etc/opt/chrome_for_testing/policies/managed/agent.json

COPY agent.py phone.py history.py cover_letter.py ./
COPY scripts/ scripts/
COPY --chmod=755 start.sh /usr/local/bin/start.sh

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_MCP_BROWSER=chromium \
    PLAYWRIGHT_MCP_SANDBOX=true

ENTRYPOINT ["start.sh"]
CMD ["python", "phone.py"]
