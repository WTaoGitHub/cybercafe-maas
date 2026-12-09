ARG BASE_IMAGE=debian@sha256:f70dc8d6a8b6a06824c92471a1a258030836b26b043881358b967bf73de7c5ab
FROM ${BASE_IMAGE} AS unpack

COPY tela.tar.gz ffmpeg.tar /tmp/
RUN cd /tmp \
    && printf '%s  %s\n' \
        d5c3255e4fef20b99bc19b211fb442e3f1e275f90a060e663fc767ed1c5ab917 tela.tar.gz \
        10a9a9487d8ac3aab85ef120cd405000a82b51e26444cdddbd5828a5ab1c3b30 ffmpeg.tar \
        | sha256sum -c - \
    && mkdir -p /opt/tela/media \
    && tar -xzf tela.tar.gz -C /opt/tela \
    && tar -xf ffmpeg.tar --strip-components=2 -C /opt/tela/media \
        --wildcards '*/bin/ffmpeg' '*/bin/ffprobe'

FROM ${BASE_IMAGE}
COPY --from=unpack /opt/tela /opt/tela
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/tela /var/lib/tela/jobs /var/lib/tela/spill
ENV PATH=/opt/tela/media:$PATH HOME=/var/lib/tela
USER 10001:10001
ENTRYPOINT ["/opt/tela/bin/tela", "serve"]
