package wisc.skinbridge;

import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.Collection;
import java.util.Collections;
import java.util.Set;
import java.util.UUID;
import java.util.WeakHashMap;
import java.util.concurrent.ConcurrentHashMap;

public class SkinBridgeHook {
    static final boolean WISC_MODE = "wisc".equals(System.getProperty("wiscskin.provider"));
    public static volatile int localPort = 0;
    public static volatile String activeUser = "";
    public static volatile String activeModel = "classic";
    public static volatile String activeHash = "";
    public static volatile String activeCapeHash = "";
    public static volatile String activeUuid = "";
    public static volatile boolean localOnly = false;

    private static final Set<String> loggedPlayers = Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());
    private static final Set<Object> localWiscProperties = Collections.newSetFromMap(
        Collections.synchronizedMap(new WeakHashMap<Object, Boolean>())
    );
    private static final String localWiscSignature = UUID.randomUUID().toString();
    private static volatile ReflectionCache cachedReflect = null;

    private static class ReflectionCache {
        final ClassLoader loader;
        final Constructor<?> propCtor3;
        final Constructor<?> propCtor2;
        final Class<?> propMapClass;
        final Class<?> multimapInterface;
        final Constructor<?> mapNoArgCtor;
        final Method putAll;
        final Method putMethod;
        final Method multimapCreate;
        final Constructor<?> mapCtorWithMultimap;

        ReflectionCache(ClassLoader cl) throws Exception {
            this.loader = cl;
            Class<?> propClass = Class.forName("com.mojang.authlib.properties.Property", true, cl);
            Constructor<?> c3 = null;
            Constructor<?> c2 = null;
            try {
                c3 = propClass.getConstructor(String.class, String.class, String.class);
            } catch (Throwable ignored) {}
            try {
                c2 = propClass.getConstructor(String.class, String.class);
            } catch (Throwable ignored) {}
            this.propCtor3 = c3;
            this.propCtor2 = c2;

            this.propMapClass = Class.forName("com.mojang.authlib.properties.PropertyMap", true, cl);
            this.multimapInterface = Class.forName("com.google.common.collect.Multimap", true, cl);

            Constructor<?> noArg = null;
            Method pAll = null;
            Method pMeth = null;
            Method mmCreate = null;
            Constructor<?> mCtor = null;

            try {
                noArg = propMapClass.getConstructor();
                pAll = noArg.getDeclaringClass().getMethod("putAll", multimapInterface);
                pMeth = noArg.getDeclaringClass().getMethod("put", Object.class, Object.class);
            } catch (NoSuchMethodException e) {
                Class<?> mmCls = Class.forName("com.google.common.collect.LinkedHashMultimap", true, cl);
                mmCreate = mmCls.getMethod("create");
                pAll = mmCls.getMethod("putAll", multimapInterface);
                pMeth = mmCls.getMethod("put", Object.class, Object.class);
                mCtor = propMapClass.getConstructor(multimapInterface);
            }

            this.mapNoArgCtor = noArg;
            this.putAll = pAll;
            this.putMethod = pMeth;
            this.multimapCreate = mmCreate;
            this.mapCtorWithMultimap = mCtor;
        }

        Object createProperty(String name, String value, String signature) throws Exception {
            if (propCtor3 != null) {
                return propCtor3.newInstance(name, value, signature);
            }
            return propCtor2.newInstance(name, value);
        }

        Object createPropertyMap(Object originalMap, Object prop, boolean replaceTextures) throws Exception {
            if (mapNoArgCtor != null) {
                Object newMap = mapNoArgCtor.newInstance();
                if (originalMap != null && putAll != null) {
                    try {
                        putAll.invoke(newMap, originalMap);
                    } catch (Exception ignored) {}
                }
                if (replaceTextures) {
                    multimapInterface.getMethod("removeAll", Object.class).invoke(newMap, "textures");
                }
                if (putMethod != null) {
                    putMethod.invoke(newMap, "textures", prop);
                }
                return newMap;
            } else {
                Object multimap = multimapCreate.invoke(null);
                if (originalMap != null && putAll != null) {
                    try {
                        putAll.invoke(multimap, originalMap);
                    } catch (Exception ignored) {}
                }
                if (replaceTextures) {
                    multimapInterface.getMethod("removeAll", Object.class).invoke(multimap, "textures");
                }
                if (putMethod != null) {
                    putMethod.invoke(multimap, "textures", prop);
                }
                return mapCtorWithMultimap.newInstance(multimap);
            }
        }
    }

    private static ReflectionCache getOrCreateCache(ClassLoader cl) throws Exception {
        ReflectionCache current = cachedReflect;
        if (current != null && current.loader == cl) {
            return current;
        }
        ReflectionCache fresh = new ReflectionCache(cl);
        cachedReflect = fresh;
        return fresh;
    }

    public static void parseArgs(String args) {
        if (args == null || args.trim().isEmpty()) {
            return;
        }
        String[] parts = args.split(",");
        for (String part : parts) {
            String[] kv = part.split("=", 2);
            if (kv.length == 2) {
                String k = kv[0].trim().toLowerCase();
                String v = kv[1].trim();
                if ("port".equals(k)) {
                    try {
                        localPort = Integer.parseInt(v);
                    } catch (Exception ignored) {}
                } else if ("user".equals(k)) {
                    activeUser = v;
                } else if ("model".equals(k)) {
                    activeModel = v;
                } else if ("hash".equals(k)) {
                    activeHash = v;
                } else if ("cape".equals(k)) {
                    activeCapeHash = v;
                } else if ("uuid".equals(k)) {
                    activeUuid = v;
                } else if ("localonly".equals(k)) {
                    localOnly = Boolean.parseBoolean(v);
                }
            } else if (kv.length == 1) {
                try {
                    localPort = Integer.parseInt(kv[0].trim());
                } catch (Exception ignored) {}
            }
        }
    }

    private static Object readMember(Object target, String currentName, String legacyName)
        throws ReflectiveOperationException {
        Method method;
        try {
            method = target.getClass().getMethod(currentName);
        } catch (NoSuchMethodException ignored) {
            method = target.getClass().getMethod(legacyName);
        }
        return method.invoke(target);
    }

    private static int bridgePort() {
        return localPort > 0 ? localPort : Integer.getInteger("wiscskin.port", 0);
    }

    private static ClassLoader profileLoader(Object profile) {
        ClassLoader loader = profile.getClass().getClassLoader();
        if (loader == null) loader = Thread.currentThread().getContextClassLoader();
        return loader != null ? loader : ClassLoader.getSystemClassLoader();
    }

    public static boolean isWiscTextureProperty(Object property) {
        if (property == null) return false;
        if (localWiscProperties.contains(property)) return true;
        try {
            if (!"textures".equals(readMember(property, "name", "getName"))) return false;
            return WiscProfileTextures.verify(
                (String) readMember(property, "value", "getValue"),
                (String) readMember(property, "signature", "getSignature")
            );
        } catch (ReflectiveOperationException | ClassCastException ignored) {
            return false;
        }
    }

    public static boolean isWiscTextureUrl(String url) {
        if (WiscProfileTextures.isAllowedUrl(url)) return true;
        int port = bridgePort();
        if (port <= 0 || url == null) return false;
        String origin = "http://127.0.0.1:" + port;
        String name = System.getProperty("wiscskin.user", activeUser);
        String skin = System.getProperty("wiscskin.hash", activeHash);
        String cape = System.getProperty("wiscskin.cape", activeCapeHash);
        return (!skin.isEmpty() && url.equals(origin + "/textures/" + name + "/" + skin + ".png"))
            || (!cape.isEmpty() && url.equals(origin + "/capes/" + cape + ".png"));
    }

    public static Object resolveWiscTextureProperties(Object originalMap, Object profile) {
        if (profile == null) return originalMap;
        try {
            ReflectionCache cache = getOrCreateCache(profileLoader(profile));
            if (originalMap != null) {
                Object textures = cache.multimapInterface.getMethod("get", Object.class).invoke(originalMap, "textures");
                if (textures instanceof Collection && !((Collection<?>) textures).isEmpty()) {
                    return originalMap;
                }
            }
            String name = (String) readMember(profile, "name", "getName");
            UUID id = (UUID) readMember(profile, "id", "getId");
            WiscProfileTextures.Texture texture = WiscProfileTextures.find(bridgePort(), id, name);
            if (texture == null) return originalMap;
            Object property = cache.createProperty("textures", texture.value, texture.signature);
            return cache.createPropertyMap(originalMap, property, true);
        } catch (Exception ignored) {
            return originalMap;
        }
    }

    public static Object getOrFillProperties(Object originalMap, Object profile) {
        if (profile == null) {
            return originalMap;
        }

        try {
            String name = (String) readMember(profile, "name", "getName");
            if (name == null || name.trim().isEmpty()) {
                return originalMap;
            }
            name = name.trim();

            UUID offlineId = UUID.nameUUIDFromBytes(("OfflinePlayer:" + name).getBytes(StandardCharsets.UTF_8));
            UUID id = (UUID) readMember(profile, "id", "getId");
            if (id == null) id = offlineId;
            String rawId = id.toString().replace("-", "");

            boolean privateCosmetics = localOnly || Boolean.getBoolean("wiscskin.localOnly");
            String configuredUser = System.getProperty("wiscskin.user", activeUser);
            String configuredUuid = System.getProperty("wiscskin.uuid", activeUuid).replace("-", "");
            boolean ownPlayer = name.equalsIgnoreCase(configuredUser)
                && (configuredUuid.isEmpty() || rawId.equalsIgnoreCase(configuredUuid)
                    || (WISC_MODE && id.equals(offlineId)));
            if (privateCosmetics && !ownPlayer) {
                return originalMap;
            }
            if (!privateCosmetics && originalMap != null) {
                try {
                    Object textures = originalMap.getClass().getMethod("get", Object.class).invoke(originalMap, "textures");
                    if (textures instanceof Collection && !((Collection<?>) textures).isEmpty()) {
                        return originalMap;
                    }
                } catch (Exception ignored) {}
            }

            // 4. Resolve port
            int port = bridgePort();
            if (port <= 0) {
                return originalMap;
            }

            // 5. Determine model
            String model = "classic";
            String sysUser = System.getProperty("wiscskin.user");
            String sysModel = System.getProperty("wiscskin.model");

            if (name.equalsIgnoreCase(activeUser) || (sysUser != null && name.equalsIgnoreCase(sysUser))) {
                if (sysModel != null && !sysModel.isEmpty()) {
                    model = sysModel;
                } else {
                    model = activeModel;
                }
            } else {
                if ((id.hashCode() & 1) != 0) {
                    model = "slim";
                }
            }

            // 6. Build textures JSON payload
            long ts = System.currentTimeMillis();

            String skinHash = activeHash;
            if (skinHash == null || skinHash.trim().isEmpty()) {
                skinHash = System.getProperty("wiscskin.hash");
            }
            if (skinHash == null || skinHash.trim().isEmpty()) {
                if (WISC_MODE) return originalMap;
                skinHash = rawId;
            }

            String textureUrl;
            if (name.equalsIgnoreCase(activeUser) || (sysUser != null && name.equalsIgnoreCase(sysUser))) {
                String skinName = WISC_MODE ? configuredUser : name;
                textureUrl = "http://127.0.0.1:" + port + "/textures/" + skinName + "/" + skinHash + ".png";
            } else {
                textureUrl = "http://127.0.0.1:" + port + "/textures/" + name + "/" + rawId + ".png";
            }

            StringBuilder json = new StringBuilder();
            json.append("{\"timestamp\":").append(ts);
            json.append(",\"profileId\":\"").append(rawId).append("\"");
            json.append(",\"profileName\":\"").append(name).append("\"");
            json.append(",\"textures\":{\"SKIN\":{\"url\":\"").append(textureUrl).append("\"");
            if ("slim".equalsIgnoreCase(model)) {
                json.append(",\"metadata\":{\"model\":\"slim\"}");
            }
            json.append("}");
            String capeHash = System.getProperty("wiscskin.cape", activeCapeHash);
            if (ownPlayer && capeHash != null && !capeHash.isEmpty()) {
                json.append(",\"CAPE\":{\"url\":\"http://127.0.0.1:").append(port);
                json.append("/capes/").append(capeHash).append(".png\"}");
            }
            json.append("}}");

            String b64 = Base64.getEncoder().encodeToString(json.toString().getBytes(StandardCharsets.UTF_8));

            ReflectionCache cache = getOrCreateCache(profileLoader(profile));
            Object prop = cache.createProperty("textures", b64, WISC_MODE ? localWiscSignature : "wiscskin_signature");
            if (WISC_MODE) {
                localWiscProperties.add(prop);
            }

            if (!WISC_MODE && loggedPlayers.add(name)) {
                System.out.println("[WiscSkinBridge] Activated skin profile for player: " + name);
            }

            return cache.createPropertyMap(originalMap, prop, privateCosmetics);

        } catch (Throwable t) {
            System.err.println("[WiscSkinBridge] Error filling properties: " + t.getMessage());
            t.printStackTrace();
            return originalMap;
        }
    }
}
