FROM ubuntu:26.04
ARG CI_UID
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 python3-gi python3-gi-cairo python3-pil gir1.2-gtk-4.0 \
    gcc libc6-dev binutils pkg-config gettext meson ninja-build lintian libpipewire-0.3-dev libspa-0.2-dev \
    libasound2t64 pipewire pipewire-bin pipewire-pulse wireplumber pulseaudio-utils \
    xvfb xauth xdotool x11-xserver-utils dbus-daemon desktop-file-utils \
    fontconfig fonts-dejavu-core fonts-noto-core \
    && rm -rf /var/lib/apt/lists/* \
    && (getent passwd "$CI_UID" >/dev/null || useradd --uid "$CI_UID" openblaster-ci)
