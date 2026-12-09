ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG PYTHON_PACKAGE_INDEX=https://pypi.org/simple

USER root
WORKDIR /opt/ComfyUI
ADD https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/4ff9e8438fef74e5953a852e9ce22b738f0c837a /tmp/comfyui.tar.gz
RUN tar -xzf /tmp/comfyui.tar.gz --strip-components=1 \
    && rm /tmp/comfyui.tar.gz \
    && (python3 -m pip check > /tmp/base-pip-check || true) \
    && python3 -m pip install --no-cache-dir --index-url "$PYTHON_PACKAGE_INDEX" -r requirements.txt \
    && (python3 -m pip check > /tmp/pip-check || diff -u /tmp/base-pip-check /tmp/pip-check) \
    && rm /tmp/base-pip-check /tmp/pip-check \
    && install -d -o 10001 -g 10001 /var/lib/comfyui /var/lib/comfyui/input /var/lib/comfyui/output /var/lib/comfyui/user

RUN groupadd --gid 10001 comfyui \
    && useradd --uid 10001 --gid 10001 --home-dir /var/lib/comfyui --no-create-home comfyui

COPY model-paths.yaml /opt/ComfyUI/model-paths.yaml
USER 10001:10001
ENTRYPOINT ["python3", "main.py", "--offline", "--disable-all-custom-nodes", "--extra-model-paths-config", "/opt/ComfyUI/model-paths.yaml", "--input-directory", "/var/lib/comfyui/input", "--output-directory", "/var/lib/comfyui/output", "--user-directory", "/var/lib/comfyui/user", "--temp-directory", "/var/lib/comfyui"]
