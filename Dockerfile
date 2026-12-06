ARG UBUNTU_IMAGE=ubuntu:26.04
FROM ${UBUNTU_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    LIBSDL3_BUILD_CONTAINER=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    binutils ca-certificates clang cmake git libc6-dev lld llvm ninja-build pkg-config python3 \
    libdbus-1-dev libdecor-0-dev libegl1-mesa-dev libibus-1.0-dev libvulkan-dev \
    libwayland-bin libwayland-dev libx11-dev libxcursor-dev libxext-dev libxi-dev \
    libxkbcommon-dev libxrandr-dev libxrender-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
ENTRYPOINT ["python3", "-m", "libsdl3_build"]
