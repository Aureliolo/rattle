# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS node
FROM rust:1.100-trixie@sha256:d8efef4176c256ac3b3a94cb964ce570e37906df5a818b4e8a0993a886b5932f

# Both stages use Debian 13. The stack tests need node, not npm.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN useradd --create-home --shell /bin/bash dev
USER dev
RUN git --version && python3 --version && rustc --version && node --version
