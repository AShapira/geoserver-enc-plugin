package org.enc.geoserver;

import static org.junit.jupiter.api.Assertions.*;
import java.nio.file.*;
import java.sql.DriverManager;
import java.util.*;
import org.geotools.api.data.*;
import org.geotools.api.filter.Filter;
import org.geotools.api.filter.sort.SortOrder;
import org.geotools.factory.CommonFactoryFinder;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;

@EnabledIfEnvironmentVariable(named="S57_TEST_FILE",matches=".+")
class S57IntegrationTest {
    @TempDir Path temp;
    Map<String,Object> params() {
        return Map.of("dbtype","s57","file",System.getenv("S57_TEST_FILE"),"cache",temp.toString(),
            "ogr2ogr",System.getenv().getOrDefault("OGR2OGR","ogr2ogr"),"namespace","https://example.org/enc");
    }
    @Test void realCellReadFilteringPaginationBoundsAndReadOnly() throws Exception {
        DataStore store=new S57DataStoreFactory().createDataStore(params());
        try {
            assertTrue(Arrays.asList(store.getTypeNames()).contains("SOUNDG"));
            assertFalse(Arrays.asList(store.getTypeNames()).contains("DSID"));
            var source=store.getFeatureSource("SOUNDG");
            assertFalse(source instanceof SimpleFeatureStore);
            assertTrue(source.getCount(Query.ALL)>0);
            assertFalse(source.getBounds().isEmpty());
            assertNotNull(source.getSchema().getDescriptor("DEPTH"));
            assertNotNull(source.getSchema().getDescriptor("LNAM"));
            assertEquals("https://example.org/enc", source.getSchema().getName().getNamespaceURI());
            var ff=CommonFactoryFinder.getFilterFactory();
            Query q=new Query("SOUNDG",ff.greater(ff.property("DEPTH"),ff.literal(5)));
            q.setSortBy(ff.sort("DEPTH",SortOrder.ASCENDING)); q.setMaxFeatures(4); q.setStartIndex(1);
            int count=0; double previous=5;
            try(var features=source.getFeatures(q).features()) {
                while(features.hasNext()) {
                    double depth=((Number)features.next().getAttribute("DEPTH")).doubleValue();
                    assertTrue(depth>=previous); previous=depth; count++;
                }
            }
            assertEquals(4,count);
            Query absent=new Query("SOUNDG",ff.bbox(source.getSchema().getGeometryDescriptor().getLocalName(),0,0,1,1,"EPSG:4326"));
            assertEquals(0,source.getFeatures(absent).size());
            assertThrows(java.io.IOException.class,()->store.getFeatureWriterAppend("SOUNDG",Transaction.AUTO_COMMIT));
            Query projected=new Query("SOUNDG",Filter.INCLUDE,new String[]{"DEPTH"}); projected.setMaxFeatures(1);
            try(var features=source.getFeatures(projected).features()) { assertEquals(1,features.next().getAttributeCount()); }
        } finally { store.dispose(); }
    }
    @Test void cacheOnlyCatalogueReadsFeaturesWithoutSourceOrConverter() throws Exception {
        Path base=Path.of(System.getenv("S57_TEST_FILE"));
        String converter=System.getenv().getOrDefault("OGR2OGR","ogr2ogr");
        Path snapshot=GdalCache.materialize(base,temp,converter,60);
        Path edge=EdgeCache.materialize(base,snapshot,converter,60);
        String key=snapshot.getFileName().toString().replace(".gpkg","");
        Path index=temp.resolve("catalogue.sqlite");
        try(var db=DriverManager.getConnection("jdbc:sqlite:"+index);var sql=db.createStatement()) {
            sql.execute("CREATE TABLE metadata(key TEXT,value TEXT)");
            sql.execute("INSERT INTO metadata VALUES ('format','enc-catalogue-cache-1')");
            sql.execute("CREATE TABLE fields(class TEXT,name TEXT,type TEXT,ordinal INTEGER)");
            sql.execute("INSERT INTO fields VALUES ('SOUNDG','DEPTH','Real',0)");
            sql.execute("CREATE TABLE cell_classes(cell TEXT,class TEXT,features INTEGER)");
            sql.execute("INSERT INTO cell_classes VALUES ('TEST','SOUNDG',1)");
            sql.execute("CREATE TABLE cells(name TEXT,path TEXT,cscale INTEGER,band INTEGER,coverage BLOB,contours TEXT,cache_key TEXT)");
            var bounds=new org.locationtech.jts.geom.Envelope(-180,180,-90,90);
            var coverage=new org.locationtech.jts.geom.GeometryFactory().toGeometry(bounds);
            try(var add=db.prepareStatement("INSERT INTO cells VALUES ('TEST','exchange/absent.000',10000,1,?,'',?)")) {
                add.setBytes(1,new org.locationtech.jts.io.WKBWriter().write(coverage));
                add.setString(2,key);
                add.executeUpdate();
            }
        }
        var params=Map.of("dbtype","s57","catalogue",index.toString(),"cache",temp.toString(),
                "ogr2ogr",temp.resolve("absent-converter").toString());
        DataStore store=new S57DataStoreFactory().createDataStore(params);
        try(var reader=store.getFeatureReader(new Query("SOUNDG"),Transaction.AUTO_COMMIT)) {
            assertTrue(reader.hasNext());
            var feature=reader.next();
            assertEquals("TEST",feature.getAttribute("_enc_cell"));
            assertNotNull(feature.getDefaultGeometry());
        } finally { store.dispose(); }

        Files.delete(edge);
        DataStore reopened=new S57DataStoreFactory().createDataStore(params);
        try(var reader=reopened.getFeatureReader(new Query("SOUNDG"),Transaction.AUTO_COMMIT)) {
            var error=assertThrows(java.io.IOException.class,reader::hasNext);
            assertTrue(error.getMessage().contains("Missing prepared"));
        } finally { reopened.dispose(); }
    }
    @Test void unchangedCellReusesSnapshot() throws Exception {
        DataStore one=new S57DataStoreFactory().createDataStore(params()); one.dispose();
        Path cache;
        try(var files=Files.list(temp)){ cache=files.filter(p->p.toString().endsWith(".gpkg")).findFirst().orElseThrow(); }
        var modified=Files.getLastModifiedTime(cache);
        DataStore two=new S57DataStoreFactory().createDataStore(params()); two.dispose();
        assertEquals(modified,Files.getLastModifiedTime(cache));
        try(var files=Files.list(temp)){ assertEquals(1,files.filter(p->p.toString().endsWith(".gpkg")).count()); }
    }
    @Test void missingIntermediateUpdateMustNotSilentlyPublishStaleData() throws Exception {
        Path original=Path.of(System.getenv("S57_TEST_FILE"));
        String stem=original.getFileName().toString().replaceFirst("\\.000$","");
        Path update=original.resolveSibling(stem+".001");
        org.junit.jupiter.api.Assumptions.assumeTrue(Files.exists(update),"Requires a NOAA sample with .001 update");
        Path source=Files.createDirectory(temp.resolve("source"));
        Path base=Files.copy(original,source.resolve(original.getFileName()));
        Files.copy(update,source.resolve(stem+".002"));
        Path cache=temp.resolve("cache");
        assertThrows(java.io.IOException.class,()->GdalCache.materialize(base,cache,
            System.getenv().getOrDefault("OGR2OGR","ogr2ogr"),30));
        try(var files=Files.list(cache)){ assertEquals(0,files.filter(p->p.toString().endsWith(".gpkg")).count()); }
    }
}
