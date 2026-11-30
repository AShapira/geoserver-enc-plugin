ARG GDAL_IMAGE=ghcr.io/osgeo/gdal:ubuntu-full-3.13.3@sha256:a1d85cd27aeb14a7644cb78e9286cddebb7e1eb4c82caaa987fc9226941e71a2
ARG GEOSERVER_WMS_IMAGE=docker.io/geoservercloud/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059
FROM ${GEOSERVER_WMS_IMAGE} AS cloud
FROM ${GDAL_IMAGE}
USER 0
WORKDIR /opt/enc
COPY --from=cloud /opt/java/openjdk /opt/java/openjdk
COPY --from=cloud /opt/app/bin/BOOT-INF/lib /opt/app/bin/BOOT-INF/lib
ENV JAVA_HOME=/opt/java/openjdk PATH="/opt/java/openjdk/bin:${PATH}" JAVA_TOOL_OPTIONS="--enable-native-access=ALL-UNNAMED"
COPY scripts/ scripts/
COPY manager/ manager/
COPY portrayal/upstream/*.csv portrayal/upstream/
COPY src/main/resources/org/enc/geoserver/cache-recipe.txt src/main/resources/org/enc/geoserver/
COPY cloud/artifacts/ /tmp/enc-plugin/
RUN cd /tmp/enc-plugin && sha256sum -c *.sha256 && mkdir -p /opt/enc/s57 && mv *.jar /opt/enc/s57/gs-s57.jar && rm -r /tmp/enc-plugin && python3 /opt/enc/scripts/inland_dictionary.py /usr/share/gdal /opt/enc/s57
ENV ENC_JAVA_CLASSPATH="/opt/enc/s57/gs-s57.jar:/opt/app/bin/BOOT-INF/lib/*" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
HEALTHCHECK CMD ["python3", "/opt/enc/scripts/manager_health.py"]
ENTRYPOINT ["python3", "/opt/enc/scripts/manager_http.py"]
