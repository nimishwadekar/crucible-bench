# One P/D transfer-stack variant: upstream vLLM OpenAI server image + UCX from
# source + NIXL rebuilt against that UCX, replacing the stock nixl wheel (which
# bundles its own private UCX under hashed sonames). The result carries exactly
# one transfer stack: ours.
#
# Build args are supplied by tasks/build.py from the launch params and the
# resolved config; UCX_COMMIT is verified against the checkout inside the build.
ARG BASE_IMAGE=docker.io/vllm/vllm-openai:v0.31.0
FROM ${BASE_IMAGE}

ARG UCX_REPO=https://github.com/openucx/ucx.git
ARG UCX_REF_KIND=tag
ARG UCX_REF_NAME
ARG UCX_COMMIT
ARG NIXL_REPO=https://github.com/ai-dynamo/nixl.git
ARG NIXL_REF=v1.4.1

# Build toolchain and CUDA dev headers. The runtime base (nvidia/cuda base-ubuntu)
# carries runtime libs only; the dev packages come from NVIDIA's apt repo already
# configured in the image. $CUDA_VERSION is set by the base image (13.0.x).
# cuda-nvml-dev: UCX's CUDA support requires nvml.h (GPU fabric discovery).
# cuda-nvcc: nixl's build-wheel.sh runs nvcc and compiles CUDA backends.
RUN set -eux; \
    v=$(echo "$CUDA_VERSION" | cut -d. -f1,2 | tr . -); \
    apt-get update --error-on=any; \
    apt-get install -y --no-install-recommends \
        git build-essential autoconf automake libtool cmake pkg-config \
        python3-dev python3-pip \
        libibverbs-dev libnuma-dev libnl-3-dev libnl-route-3-dev \
        cuda-nvrtc-dev-$v cuda-cudart-dev-$v cuda-nvml-dev-$v cuda-nvcc-$v; \
    rm -rf /var/lib/apt/lists/*

# 1. UCX from source -> /opt/ucx, using NIXL CI's own configure flags so the
#    only variable between variants is the UCX version (no gdrcopy anywhere:
#    controlled comparison, recorded in BUILD_INFO.json).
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
        --prefix=/opt/ucx; \
    make -j"$(nproc)"; \
    make install-strip; \
    ldconfig; \
    rm -rf /tmp/ucx

# 2. NIXL from source, linked against /opt/ucx, following nixl's own CI path
#    (contrib/Dockerfile.manylinux + contrib/build-wheel.sh): meson setup with
#    -Ducx_path, ninja install, then build-wheel.sh packages the wheel with
#    auditwheel vendoring the UCX libs. The wheel is force-reinstalled over the
#    stock one, which also removes the stock bundled UCX with it.
RUN set -eux; \
    git init /tmp/nixl; \
    git -C /tmp/nixl remote add origin "$NIXL_REPO"; \
    git -C /tmp/nixl fetch --depth=1 origin "$NIXL_REF"; \
    git -C /tmp/nixl checkout --detach FETCH_HEAD; \
    cd /tmp/nixl; \
    python3 -m pip install --no-cache-dir --upgrade pip uv meson meson-python pybind11 patchelf pyyaml 'setuptools>=80.9.0' auditwheel tomlkit; \
    mkdir -p /workspace; \
    meson setup build/ --prefix=/usr/local/nixl --buildtype=release \
        -Ducx_path=/opt/ucx \
        -Dcudapath_lib="/usr/local/cuda/lib64" \
        -Dcudapath_inc="/usr/local/cuda/include" \
        -Drelease_wheel=true \
        -Dbuild_tests=false -Dbuild_examples=false; \
    cd build && ninja && ninja install && cd ..; \
    ./contrib/build-wheel.sh \
        --python-version 3.12 \
        --platform manylinux_2_28_x86_64 \
        --ucx-plugins-dir /opt/ucx/lib/ucx \
        --nixl-plugins-dir /usr/local/nixl/lib64/plugins \
        --output-dir dist; \
    python3 -m pip install --force-reinstall --no-deps dist/nixl_cu13*.whl; \
    rm -rf /tmp/nixl

ENV LD_LIBRARY_PATH=/opt/ucx/lib:${LD_LIBRARY_PATH}

# 3. Provenance, baked into the image: what was built, from what, on what.
COPY build_info.py /tmp/build_info.py
RUN set -eux; \
    python3 /tmp/build_info.py; \
    rm /tmp/build_info.py; \
    /opt/ucx/bin/ucx_info -v; \
    python3 -c "import nixl; print('nixl', nixl.__version__)"
