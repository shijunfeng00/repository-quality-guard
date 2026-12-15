package dev.rqgtest;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Serialize an already executed Java batch using the dependency-free result/v1 contract. */
public final class ResultV1 {
    private ResultV1() {}

    public static String toJson(BatchResult batch, String target, List<Path> sourcePaths) throws IOException {
        if (target == null || target.isBlank() || sourcePaths == null || sourcePaths.isEmpty()) {
            throw new IllegalArgumentException("nonempty target and real source files required");
        }
        var hashes = new LinkedHashMap<String,String>();
        for (Path path : sourcePaths) {
            if (path == null) throw new IllegalArgumentException("null source path");
            Path canonical = path.toRealPath();
            if (hashes.containsKey(canonical.toString())) throw new IllegalArgumentException("duplicate source path");
            hashes.put(canonical.toString(), sha256(canonical));
        }
        int passed = 0;
        StringBuilder samples = new StringBuilder("[");
        for (var sample : batch.samples()) {
            if (samples.length() > 1) samples.append(',');
            if (sample.status() == SampleResult.Status.PASS) passed++;
            samples.append("{\"name\":").append(json(sample.id()))
                .append(",\"status\":").append(json(sample.status().name()))
                .append(",\"detail\":").append(json(sample.detail())).append('}');
        }
        samples.append(']');
        StringBuilder identities = new StringBuilder("{");
        for (var entry : hashes.entrySet()) {
            if (identities.length() > 1) identities.append(',');
            identities.append(json(entry.getKey())).append(':').append(json(entry.getValue()));
        }
        identities.append('}');
        return "{\"protocol_version\":\"rqgtest/result/v1\""+
            ",\"executor\":\"rqgtest/java\",\"language\":\"java\""+
            ",\"target\":"+json(target)+
            ",\"environment\":{\"runtime\":"+json(System.getProperty("java.version"))+
            ",\"platform\":"+json(System.getProperty("os.name")+"/"+System.getProperty("os.arch"))+"}"+
            ",\"passed\":"+passed+",\"total\":"+batch.samples().size()+
            ",\"succeeded\":"+batch.passed()+",\"invalid\":null"+
            ",\"samples\":"+samples+",\"case_sha256\":"+identities+"}";
    }

    private static String sha256(Path path) throws IOException {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            try (InputStream stream = Files.newInputStream(path)) {
                byte[] bytes = new byte[8192];
                int count;
                while ((count = stream.read(bytes)) != -1) digest.update(bytes, 0, count);
            }
            return java.util.HexFormat.of().formatHex(digest.digest());
        } catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
    }

    private static String json(String raw) {
        StringBuilder out = new StringBuilder("\"");
        for (int i=0; i<raw.length(); i++) {
            char ch = raw.charAt(i);
            switch (ch) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (ch < 0x20) out.append(String.format("\\u%04x", (int) ch));
                    else out.append(ch);
                }
            }
        }
        return out.append('"').toString();
    }
}
