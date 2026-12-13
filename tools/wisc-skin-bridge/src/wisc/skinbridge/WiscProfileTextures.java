package wisc.skinbridge;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyFactory;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.Base64;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

final class WiscProfileTextures {
    private static final String API = System.getProperty("wiscskin.wiscApi", "");
    private static final PublicKey PUBLIC_KEY = loadPublicKey();
    private static final Pattern PLAYER_NAME = Pattern.compile("[A-Za-z0-9_]{3,16}");
    private static final Pattern TEXTURE_PATH = Pattern.compile(
        "(?:skins/[0-9a-f-]{36}/skin|capes/[0-9a-f-]{36}/cape)-(?:[0-9a-f]{24}|[0-9a-f]{32})\\.png"
    );
    private static final ConcurrentHashMap<String, CachedTexture> CACHE = new ConcurrentHashMap<>();
    private static final Semaphore REQUESTS = new Semaphore(4);

    static final class Texture {
        final String value;
        final String signature;

        Texture(String value, String signature) {
            this.value = value;
            this.signature = signature;
        }
    }

    private static final class CachedTexture {
        final Texture texture;
        final long expiresAt;

        CachedTexture(Texture texture) {
            this.texture = texture;
            this.expiresAt = System.nanoTime() + TimeUnit.SECONDS.toNanos(texture == null ? 30 : 300);
        }
    }

    private static PublicKey loadPublicKey() {
        try {
            byte[] der = Base64.getDecoder().decode(System.getProperty("wiscskin.wiscPublicKey", ""));
            return KeyFactory.getInstance("RSA").generatePublic(new X509EncodedKeySpec(der));
        } catch (GeneralSecurityException | IllegalArgumentException ignored) {
            return null;
        }
    }

    static boolean isAllowedUrl(String url) {
        String prefix = API + "/textures/";
        return PUBLIC_KEY != null && !API.isEmpty() && url != null && url.startsWith(prefix)
            && TEXTURE_PATH.matcher(url.substring(prefix.length())).matches();
    }

    static boolean verify(String value, String signature) {
        if (PUBLIC_KEY == null || value == null || signature == null
            || value.length() > 32 * 1024 || signature.length() > 2048) {
            return false;
        }
        try {
            Signature verifier = Signature.getInstance("SHA1withRSA");
            verifier.initVerify(PUBLIC_KEY);
            verifier.update(value.getBytes(StandardCharsets.UTF_8));
            return verifier.verify(Base64.getDecoder().decode(signature));
        } catch (GeneralSecurityException | IllegalArgumentException ignored) {
            return false;
        }
    }

    static Texture find(int port, UUID id, String name) {
        if (PUBLIC_KEY == null || port <= 0 || id == null
            || name == null || !PLAYER_NAME.matcher(name).matches()) {
            return null;
        }
        UUID offlineId = UUID.nameUUIDFromBytes(("OfflinePlayer:" + name).getBytes(StandardCharsets.UTF_8));
        if (id.version() != 4 && !id.equals(offlineId)) return null;
        String rawId = id.toString().replace("-", "");
        String cacheKey = rawId + "/" + name.toLowerCase(Locale.ROOT);
        CachedTexture cached = CACHE.get(cacheKey);
        if (cached != null && cached.expiresAt > System.nanoTime()) {
            return cached.texture;
        }
        if (CACHE.size() >= 256) {
            CACHE.clear();
        }
        CachedTexture result = CACHE.compute(cacheKey, (ignored, entry) -> {
            if (entry != null && entry.expiresAt > System.nanoTime()) {
                return entry;
            }
            if (!REQUESTS.tryAcquire()) {
                return null;
            }
            try {
                return new CachedTexture(fetch(port, rawId, name));
            } finally {
                REQUESTS.release();
            }
        });
        return result == null ? null : result.texture;
    }

    private static Texture fetch(int port, String id, String name) {
        HttpURLConnection connection = null;
        try {
            URL url = new URL("http://127.0.0.1:" + port + "/wisc-textures/" + id + "/" + name);
            connection = (HttpURLConnection) url.openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(250);
            connection.setReadTimeout(1800);
            if (connection.getResponseCode() != 200) {
                return null;
            }
            int length = connection.getContentLength();
            if (length <= 0 || length > 32 * 1024) {
                return null;
            }
            try (BufferedReader input = new BufferedReader(
                new InputStreamReader(connection.getInputStream(), StandardCharsets.US_ASCII)
            )) {
                String value = input.readLine();
                String signature = input.readLine();
                return verify(value, signature) ? new Texture(value, signature) : null;
            }
        } catch (IOException ignored) {
            return null;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }
}
