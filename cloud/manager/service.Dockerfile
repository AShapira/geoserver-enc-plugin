ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY cloud/artifacts/ /tmp/enc-plugin/
USER 0
RUN cd /tmp/enc-plugin && sha256sum -c *.sha256 && mv *.jar /opt/app/bin/BOOT-INF/lib/gs-s57.jar && rm -r /tmp/enc-plugin && echo '- "BOOT-INF/lib/gs-s57.jar"' >> /opt/app/bin/BOOT-INF/classpath.idx
ENV AOT_MODE=off
USER 1000:1000
