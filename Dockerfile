# syntax=docker/dockerfile:1
# provocative-cli container image.
#
#   docker run --rm --privileged --network host \
#     -v /:/host:ro -v "$PWD":/out \
#     ghcr.io/provocative-science/provocative-cli:latest bundle -o /out
#
# Why those flags: --privileged lets the diagnostics read PCI config space, InfiniBand
# management devices and the kernel log; --network host makes the report show the host's
# address (its name is read from the host's /etc/hostname); -v /:/host:ro gives read-only access to the host's files, so the
# host's own nvidia-smi, mlxlink and journalctl are used (through chroot) when the image lacks
# them. Nothing on the host is changed. Add --gpus all where the NVIDIA container toolkit is
# installed (optional: the host's nvidia-smi is used otherwise).

ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

FROM ${PYTHON_IMAGE} AS build
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
COPY tools/build_zipapp.py ./tools/
RUN python -m pip wheel --no-deps --no-cache-dir -w /dist . \
 && python tools/build_zipapp.py /dist/provocative.pyz

FROM ${PYTHON_IMAGE}
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="provocative-cli" \
      org.opencontainers.image.description="Health checks and support bundles for GPU servers hosted by Provocative" \
      org.opencontainers.image.source="https://github.com/provocative-science/provocative-cli" \
      org.opencontainers.image.licenses="LicenseRef-provocative-cli" \
      org.opencontainers.image.vendor="Provocative Science Holdings, Inc." \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
# Open-source diagnostics only (no NVIDIA proprietary binaries in the image): the host's
# driver tools and NVIDIA MFT are used from the host mount when present.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      infiniband-diags ibverbs-utils ibverbs-providers iproute2 mstflint pciutils pci.ids dmidecode \
      ipmitool procps \
 && rm -rf /var/lib/apt/lists/*
COPY LICENSE /usr/local/share/doc/provocative-cli/LICENSE
COPY --from=build /dist /dist
RUN python -m pip install --no-cache-dir --no-deps /dist/*.whl \
 && cp /dist/provocative.pyz /usr/local/share/provocative.pyz \
 && rm -rf /dist
ENV PROVOCATIVE_HOST_ROOT=/host \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /out
ENTRYPOINT ["provocative"]
CMD ["doctor"]
