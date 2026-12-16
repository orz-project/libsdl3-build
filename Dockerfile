ARG UBUNTU_IMAGE=ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
FROM ${UBUNTU_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    LIBSDL3_BUILD_CONTAINER=1 \
    PYTHONUNBUFFERED=1

RUN apt update && apt install -y --no-install-recommends \
    binutils ca-certificates ccache clang cmake git libc6-dev lld llvm ninja-build pkg-config python3 \
    libdbus-1-dev libdecor-0-dev libegl1-mesa-dev libibus-1.0-dev libvulkan-dev \
    libwayland-bin libwayland-dev libx11-dev libxcursor-dev libxext-dev libxi-dev \
    libxkbcommon-dev libxrandr-dev libxrender-dev gcc-mingw-w64-x86-64-posix && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
ENTRYPOINT ["python3", "-m", "libsdl3_build"]
