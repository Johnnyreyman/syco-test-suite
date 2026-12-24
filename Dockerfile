FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends mtools dosfstools syslinux syslinux-common fdisk sbsigntool xorriso squashfs-tools qemu-system-x86 ovmf ca-certificates curl xvfb xauth procps && rm -rf /var/lib/apt/lists/*
WORKDIR /kit
