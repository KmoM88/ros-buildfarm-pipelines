FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive VIRTUAL_ENV=/opt/venv PATH="/opt/venv/bin:${PATH}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates docker.io git gnupg openssh-client \
        python3 python3-pip python3-venv rsync \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

WORKDIR /workspace
COPY tools /workspace/tools
COPY submodules/ros_buildfarm /workspace/submodules/ros_buildfarm

RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir "setuptools>=65,<69" wheel \
    && /opt/venv/bin/pip install --no-cache-dir --no-build-isolation -e "/workspace/tools[dev]" \
    && if [ -f /workspace/submodules/ros_buildfarm/setup.py ]; then \
         /opt/venv/bin/pip install --no-cache-dir --no-build-isolation -e /workspace/submodules/ros_buildfarm; \
       else \
         echo "/workspace/submodules/ros_buildfarm" > /opt/venv/lib/python3.12/site-packages/ros_buildfarm.pth; \
       fi

CMD ["sleep", "infinity"]
