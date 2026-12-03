ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG NIXL_REPO
ARG NIXL_REF_KIND
ARG NIXL_REF_NAME
ARG NIXL_COMMIT

COPY build.sh /tmp/build_nixl.sh
RUN bash /tmp/build_nixl.sh && rm /tmp/build_nixl.sh
