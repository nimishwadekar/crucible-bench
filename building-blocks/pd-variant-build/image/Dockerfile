# One P/D transfer-stack variant: upstream vLLM OpenAI server image + UCX from
# source + NIXL rebuilt against that UCX, replacing the stock nixl wheel (which
# bundles its own private UCX under hashed sonames). The result carries exactly
# one transfer stack: ours.
#
# Build args are supplied by tasks/build.py from the launch params and the
# resolved config; UCX_COMMIT is verified against the checkout inside the build.
ARG BASE_IMAGE=docker.io/vllm/vllm-openai:v0.31.0
FROM ${BASE_IMAGE}

ARG BASE_IMAGE
ARG UCX_REPO=https://github.com/openucx/ucx.git
ARG UCX_REF_KIND=tag
ARG UCX_REF_NAME
ARG UCX_COMMIT
ARG NIXL_REPO=https://github.com/ai-dynamo/nixl.git
ARG NIXL_REF=v1.4.1
ARG NIXL_COMMIT

# Build toolchain and CUDA dev headers. The runtime base (nvidia/cuda base-ubuntu)
# carries runtime libs only; the dev packages come from NVIDIA's apt repo already
# configured in the image. $CUDA_VERSION is set by the base image (13.0.x).
# cuda-nvml-dev: UCX's CUDA support requires nvml.h (GPU fabric discovery).
# cuda-nvcc: nixl's build-wheel.sh runs nvcc and compiles CUDA backends.
# libcufile-dev: the GDS plugins need cufile.h; the stock nixl wheel ships GDS,
# so we build it too rather than disable it (matches the baseline's plugin set).
RUN set -eux; \
    v=$(echo "$CUDA_VERSION" | cut -d. -f1,2 | tr . -); \
    apt-get update --error-on=any; \
    apt-get install -y --no-install-recommends \
        git build-essential autoconf automake libtool cmake pkg-config \
        python3-dev python3-pip \
        libibverbs-dev libnuma-dev libnl-3-dev libnl-route-3-dev \
        cuda-nvrtc-dev-$v cuda-cudart-dev-$v cuda-nvml-dev-$v cuda-nvcc-$v \
        libcufile-dev-$v; \
    rm -rf /var/lib/apt/lists/*

# 1. UCX from source -> /usr/local (the system path nixl's CI uses, so both the
#    outer meson build and the wheel build's internal meson find it), using
#    NIXL CI's own configure flags so the only variable between variants is
#    the UCX version (no gdrcopy anywhere: controlled comparison, recorded in
#    BUILD_INFO.json).
RUN set -eux; \
    git init /tmp/ucx; \
    git -C /tmp/ucx remote add origin "$UCX_REPO"; \
    case "$UCX_REF_KIND" in \
      branch) fetch_ref="refs/heads/$UCX_REF_NAME" ;; \
      tag)    fetch_ref="refs/tags/$UCX_REF_NAME" ;; \
      commit) fetch_ref="$UCX_COMMIT" ;; \
      *) echo "unsupported UCX ref kind: $UCX_REF_KIND" >&2; exit 1 ;; \
    esac; \
    git -C /tmp/ucx fetch --depth=1 origin "$fetch_ref"; \
    git -C /tmp/ucx checkout --detach "$UCX_COMMIT"; \
    test "$(git -C /tmp/ucx rev-parse HEAD)" = "$UCX_COMMIT"; \
    cd /tmp/ucx; \
    ./autogen.sh; \
    ./contrib/configure-release-mt \
        --enable-shared --disable-static --disable-doxygen-doc \
        --enable-optimizations --enable-cma --enable-devel-headers \
        --with-cuda=/usr/local/cuda --with-verbs --with-dm \
        --without-gdrcopy --with-efa --without-dc --without-rdmacm --without-gga \
        --prefix=/usr/local; \
    make -j4; \
    make install-strip; \
    ldconfig; \
    rm -rf /tmp/ucx

# 2. NIXL from source, linked against /usr/local UCX. We drive meson-python
#    directly (uv build, like nixl's build-wheel.sh) instead of calling that
#    script: its auditwheel repair step refuses our wheel because Ubuntu
#    24.04's glibc (2.39) is newer than the manylinux_2_28 standard (2.28).
#    That tag exists for PyPI distribution to old distros; this wheel installs
#    only into this image, whose glibc satisfies every symbol. The UCX libs
#    stay at /usr/local (LD_LIBRARY_PATH below) instead of being vendored.
#    Parallelism capped at -j4: pirate builder pods OOM above that.
ENV MAX_JOBS=4 CMAKE_BUILD_PARALLEL_LEVEL=4
RUN set -eux; \
    git init /tmp/nixl; \
    git -C /tmp/nixl remote add origin "$NIXL_REPO"; \
    git -C /tmp/nixl fetch --depth=1 origin "${NIXL_COMMIT:-$NIXL_REF}"; \
    git -C /tmp/nixl checkout --detach FETCH_HEAD; \
    if [ -n "$NIXL_COMMIT" ]; then test "$(git -C /tmp/nixl rev-parse HEAD)" = "$NIXL_COMMIT"; fi; \
    cd /tmp/nixl; \
    python3 -m pip install --no-cache-dir --upgrade pip uv meson meson-python pybind11 patchelf pyyaml 'setuptools>=80.9.0' tomlkit; \
    mkdir -p /workspace; \
    meson setup build/ --prefix=/usr/local/nixl --buildtype=release \
        -Ducx_path=/usr/local \
        -Dcudapath_lib="/usr/local/cuda/lib64" \
        -Dcudapath_inc="/usr/local/cuda/include" \
        -Drelease_wheel=true \
        -Dbuild_tests=false -Dbuild_examples=false; \
    cd build && ninja -j4 && ninja install && cd .. && \
    ./contrib/tomlutil.py --wheel-name nixl-cu13 pyproject.toml && \
    uv build --wheel --no-build-isolation --out-dir dist && \
    python3 -m pip install --force-reinstall --no-deps dist/nixl_cu13*.whl && \
    rm -rf /tmp/nixl

ENV LD_LIBRARY_PATH=/usr/local/lib:${LD_LIBRARY_PATH}

# 3. Provenance, baked into the image: what was built, from what, on what.
COPY build_info.py /tmp/build_info.py
RUN set -eux; \
    python3 /tmp/build_info.py; \
    rm /tmp/build_info.py; \
    /usr/local/bin/ucx_info -v; \
    python3 -c "import nixl; import importlib.metadata as m; print('nixl', m.version('nixl-cu13'))"
