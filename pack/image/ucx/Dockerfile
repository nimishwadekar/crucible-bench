# Shared CUDA/UCX build base. Later task images layer NIXL and vLLM on top.
ARG CUDA_VERSION=12.8.1
FROM docker.io/nvidia/cuda:${CUDA_VERSION}-devel-ubuntu24.04

ARG CUDA_VERSION
ARG UCX_REPO
ARG UCX_REF_KIND
ARG UCX_REF_NAME
ARG UCX_COMMIT

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
      autoconf \
      automake \
      build-essential \
      ca-certificates \
      cmake \
      git \
      libibverbs-dev \
      libffi-dev \
      libnuma-dev \
      libtool \
      libnl-3-dev \
      libnl-route-3-dev \
      libssl-dev \
      librdmacm-dev \
      ninja-build \
      meson \
      pkg-config \
      python3-dev \
      python3-pip \
      python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/build-tools \
    && /opt/build-tools/bin/python -m pip install --no-cache-dir --upgrade \
      pip uv meson-python ninja pybind11 tomlkit

RUN set -eux; \
    git init /tmp/ucx; \
    git -C /tmp/ucx remote add origin "$UCX_REPO"; \
    case "$UCX_REF_KIND" in \
      branch) fetch_ref="refs/heads/$UCX_REF_NAME" ;; \
      tag) fetch_ref="refs/tags/$UCX_REF_NAME" ;; \
      commit) fetch_ref="$UCX_COMMIT" ;; \
      *) echo "unsupported UCX ref kind: $UCX_REF_KIND" >&2; exit 1 ;; \
    esac; \
    git -C /tmp/ucx fetch --depth=1 origin "$fetch_ref"; \
    git -C /tmp/ucx checkout --detach "$UCX_COMMIT"; \
    actual_commit="$(git -C /tmp/ucx rev-parse HEAD)"; \
    test "$actual_commit" = "$UCX_COMMIT"; \
    cd /tmp/ucx; \
    ./autogen.sh; \
    ./configure \
      --prefix=/opt/ucx \
      --enable-mt \
      --enable-shared \
      --disable-static \
      --enable-optimizations \
      --enable-cma \
      --enable-devel-headers \
      --with-cuda=/usr/local/cuda \
      --with-verbs; \
    make -j4; \
    make install; \
    rm -rf /tmp/ucx

ENV PATH="/opt/build-tools/bin:/opt/vllm/venv/bin:/opt/ucx/bin:${PATH}"
ENV CUDA_VERSION="${CUDA_VERSION}"
ENV LD_LIBRARY_PATH="/opt/nixl/lib:/opt/nixl/lib/ucx:/opt/ucx/lib:/opt/ucx/lib/ucx:/usr/local/cuda/lib64"
ENV PKG_CONFIG_PATH="/opt/nixl/lib/pkgconfig:/opt/ucx/lib/pkgconfig:/opt/ucx/lib/ucx/pkgconfig"

CMD ["ucx_info", "-v"]
