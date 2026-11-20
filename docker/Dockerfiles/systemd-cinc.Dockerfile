FROM ubuntu:24.04

ARG COOKBOOK_JENKINS_REF=70d80706d65ad71d95cad551edb3d9500d487270
ENV DEBIAN_FRONTEND=noninteractive container=docker CHEF_LICENSE=accept

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates ccache cron curl dbus git gnupg needrestart \
        openssh-client procps python3 python3-psutil rsync systemd systemd-sysv \
    && rm -rf /var/lib/apt/lists/* \
    && systemctl mask getty.target \
    && git config --system --add safe.directory '*'

RUN curl -fsSL https://omnitruck.cinc.sh/install.sh | bash -s -- -P cinc -v 19

RUN mkdir -p /etc/cinc/cookbooks /etc/modprobe.d \
    && git clone https://github.com/ros-infrastructure/cookbook-jenkins.git /etc/cinc/cookbooks/jenkins \
    && git -C /etc/cinc/cookbooks/jenkins checkout "${COOKBOOK_JENKINS_REF}" \
    && rm -rf /etc/cinc/cookbooks/jenkins/.git

RUN printf '%s\n' \
    '[Unit]' \
    'Description=Read-only Git Daemon for Local Buildfarm Repositories' \
    'After=network.target' \
    '[Service]' \
    'ExecStartPre=/bin/mkdir -p /var/repos/git' \
    'ExecStart=/usr/bin/git daemon --reuseaddr --base-path=/var/repos/git --export-all --listen=0.0.0.0 --port=9418 /var/repos/git' \
    'Restart=always' \
    'RestartSec=2' \
    '[Install]' \
    'WantedBy=multi-user.target' \
    > /etc/systemd/system/git-daemon.service

STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
