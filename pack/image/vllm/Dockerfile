ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG VLLM_REPO
ARG VLLM_REF_KIND
ARG VLLM_REF_NAME
ARG VLLM_COMMIT
ARG CUDA_VERSION

COPY build.sh /tmp/build_vllm.sh
RUN bash /tmp/build_vllm.sh && rm /tmp/build_vllm.sh
