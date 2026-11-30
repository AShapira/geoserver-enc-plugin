FROM docker.io/geoservercloud/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059 AS api
FROM docker.io/library/eclipse-temurin:25-jdk@sha256:d1b500f1a2a8e2cb1b0fa84e21c4a52963050cbd46b8a53fcb6a8eec0f57675f AS compiler
COPY --from=api /opt/app/bin/BOOT-INF/lib /api
COPY src/main /src
COPY portrayal/upstream /portrayal
COPY LICENSE NOTICE.md /notices/
RUN mkdir -p /classes/org/enc/geoserver/s52 && \
    javac -proc:none --release 17 -cp '/api/*' -d /classes /src/java/org/enc/geoserver/*.java && \
    cp -R /src/resources/. /classes/ && cp /portrayal/* /classes/org/enc/geoserver/s52/ && \
    cp /notices/* /classes/META-INF/ && cd /classes && \
    find . -type f | LC_ALL=C sort > /files && \
    jar --create --date=2026-01-01T00:00:00Z --file=/gs-s57-cloud-3.0.0.jar @/files
FROM scratch
COPY --from=compiler /gs-s57-cloud-3.0.0.jar /
