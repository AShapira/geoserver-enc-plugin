ARG BASE_IMAGE=docker.io/geoservercloud/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059
FROM ${BASE_IMAGE}
USER 0
WORKDIR /opt/enc
ARG DEPENDENCY_SOURCE=bundle
COPY cloud/manager/amd64.lock cloud/manager/install-debs.sh ./
RUN --mount=type=secret,id=apt_sources --mount=type=secret,id=apt_auth --mount=type=secret,id=apt_key --mount=type=secret,id=apt_ca sh ./install-debs.sh
COPY scripts/ scripts/
COPY manager/ manager/
COPY portrayal/upstream/*.csv portrayal/upstream/
COPY src/main/resources/org/enc/geoserver/cache-recipe.txt src/main/resources/org/enc/geoserver/
COPY cloud/artifacts/ /tmp/enc-plugin/
RUN cd /tmp/enc-plugin && sha256sum -c *.sha256 && mkdir -p /opt/enc/s57 && mv *.jar /opt/enc/s57/gs-s57.jar && rm -r /tmp/enc-plugin && python3 /opt/enc/scripts/inland_dictionary.py /usr/share/gdal /opt/enc/s57
ENV ENC_JAVA_CLASSPATH="/opt/enc/s57/gs-s57.jar:/opt/app/bin/BOOT-INF/lib/*" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
HEALTHCHECK CMD curl -fsS "http://127.0.0.1:${ENC_MANAGER_PORT:-18765}/" >/dev/null || exit 1
ENTRYPOINT ["python3", "/opt/enc/scripts/manager_http.py"]
