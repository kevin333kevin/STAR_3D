# Reproducible build image for the LoL cross-die DPL experiment.
# The evaluation image is referenced by digest; do not replace it with a tag.
FROM shiyunqi/open3dbench:eval@sha256:32ab6667ca2a0708a6462b44a07cf6092828c3263f8a606c0184f31490e02235

ARG OPENROAD_COMMIT=8396d08669f418279c89b5bbd4d7e3f5204d3288
ARG CUDD_TAG=3.0.0
ARG LEMON_TAG=1.3.1
ARG BUILD_JOBS=8
ARG DEP_BUILD_JOBS=8
ARG SPDLOG_TAG=v1.6.0
ARG YOSYS_COMMIT=77005b69a2f693425294dab62c49164edb15bf10

ENV DEBIAN_FRONTEND=noninteractive
ENV OPENROAD_COMMIT=${OPENROAD_COMMIT}

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       autoconf automake bison build-essential ca-certificates flex \
       gawk git libeigen3-dev libffi-dev libreadline-dev libspdlog-dev libtool \
       pkg-config python3 swig tcl-dev wget zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# The upstream evaluation image does not contain an RTL synthesis executable.
RUN git clone https://github.com/The-OpenROAD-Project/yosys.git /tmp/yosys \
    && git -C /tmp/yosys checkout --detach "${YOSYS_COMMIT}" \
    && git -C /tmp/yosys submodule update --init --recursive \
    && make -C /tmp/yosys config-gcc \
    && make -C /tmp/yosys -j"${DEP_BUILD_JOBS}" PREFIX=/opt/star3d-yosys \
    && make -C /tmp/yosys install PREFIX=/opt/star3d-yosys \
    && rm -rf /tmp/yosys

RUN git clone --depth 1 --branch "${SPDLOG_TAG}" \
      https://github.com/gabime/spdlog.git /tmp/spdlog \
    && cmake -S /tmp/spdlog -B /tmp/spdlog/build \
         -DCMAKE_BUILD_TYPE=Release \
         -DSPDLOG_BUILD_SHARED=OFF \
         -DSPDLOG_BUILD_EXAMPLE=OFF \
         -DSPDLOG_BUILD_TESTS=OFF \
         -DCMAKE_INSTALL_PREFIX=/usr/local \
    && cmake --build /tmp/spdlog/build --target install -j"${DEP_BUILD_JOBS}" \
    && rm -rf /tmp/spdlog

ARG BOOST_VERSION=1.80.0
RUN wget -q https://archives.boost.io/release/${BOOST_VERSION}/source/boost_1_80_0.tar.gz \
    && tar -xf boost_1_80_0.tar.gz \
    && cd boost_1_80_0 \
    && ./bootstrap.sh --prefix=/opt/boost \
    && ./b2 --with-iostreams --with-test --with-serialization \
         --with-system --with-thread -j"$(nproc)" install \
    && cd / \
    && rm -rf /boost_1_80_0 boost_1_80_0.tar.gz

# OpenSTA's optional BDD and the Steiner-tree builder are dependencies of this
# OpenROAD commit. Tags are pinned and their source trees are built in-image.
RUN git clone --depth 1 --branch ${CUDD_TAG} \
      https://github.com/The-OpenROAD-Project/cudd.git /tmp/cudd \
    && cd /tmp/cudd \
    && autoreconf -fi \
    && ./configure --prefix=/usr/local --enable-shared=no \
    && make -j"$(nproc)" \
    && make install \
    && rm -rf /tmp/cudd

RUN git clone --depth 1 --branch ${LEMON_TAG} \
      https://github.com/The-OpenROAD-Project/lemon-graph.git /tmp/lemon \
    && cmake -S /tmp/lemon -B /tmp/lemon/build \
         -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local \
    && cmake --build /tmp/lemon/build --target install -j"$(nproc)" \
    && rm -rf /tmp/lemon

COPY openroad-src /opt/openroad-src

RUN test "$(git -C /opt/openroad-src rev-parse HEAD)" = "${OPENROAD_COMMIT}" \
    && cmake -S /opt/openroad-src -B /opt/openroad-src/build \
         -DCMAKE_BUILD_TYPE=Release \
         -DENABLE_TESTS=OFF \
         -DBUILD_PYTHON=OFF \
         -DLINK_TIME_OPTIMIZATION=OFF \
         -DBoost_ROOT=/opt/boost \
         -DBoost_NO_SYSTEM_PATHS=ON \
         -DCUDD_DIR=/usr/local \
         -DLEMON_ROOT=/usr/local \
     && cmake --build /opt/openroad-src/build --target openroad -j"${BUILD_JOBS}"


ENTRYPOINT ["/opt/openroad-src/build/src/openroad"]
