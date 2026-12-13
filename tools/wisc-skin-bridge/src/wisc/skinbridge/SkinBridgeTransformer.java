package wisc.skinbridge;

import java.lang.instrument.ClassFileTransformer;
import java.security.ProtectionDomain;
import wisc.skinbridge.asm.ClassReader;
import wisc.skinbridge.asm.ClassVisitor;
import wisc.skinbridge.asm.ClassWriter;
import wisc.skinbridge.asm.Label;
import wisc.skinbridge.asm.MethodVisitor;
import wisc.skinbridge.asm.Opcodes;

public class SkinBridgeTransformer implements ClassFileTransformer {
    private final boolean wiscMode = SkinBridgeHook.WISC_MODE;

    @Override
    public byte[] transform(ClassLoader loader, String className, Class<?> classBeingRedefined,
                            ProtectionDomain protectionDomain, byte[] classfileBuffer) {
        if (className == null) {
            return null;
        }

        try {
            if ("com/mojang/authlib/GameProfile".equals(className)) {
                return transformGameProfile(classfileBuffer);
            }
            if (wiscMode) {
                return transformWiscTextures(className, classfileBuffer);
            }
            if ("com/mojang/authlib/properties/Property".equals(className)) {
                return transformProperty(classfileBuffer);
            }
            if ("com/mojang/authlib/yggdrasil/TextureUrlChecker".equals(className)) {
                return transformTextureUrlChecker(classfileBuffer);
            }
            if ("com/mojang/authlib/services/MinecraftServicesDiscoveryService".equals(className)) {
                return transformDiscoveryService(classfileBuffer);
            }
            if ("com/mojang/authlib/services/MinecraftServicesSessionService".equals(className)) {
                return transformServicesSessionService(classfileBuffer);
            }
            if ("com/mojang/authlib/minecraft/MinecraftProfileTextures".equals(className)) {
                return transformProfileTextures(classfileBuffer);
            }
            if ("net/minecraft/world/entity/player/PlayerSkin".equals(className)) {
                return transformPlayerSkin(classfileBuffer);
            }
            if ("com/mojang/authlib/yggdrasil/YggdrasilMinecraftSessionService".equals(className)) {
                return transformLegacySessionService(classfileBuffer);
            }
            if ("moe/yushi/authlibinjector/transform/support/SkinWhitelistTransformUnit".equals(className)) {
                return transformAuthlibInjectorWhitelist(classfileBuffer);
            }
        } catch (Throwable t) {
            System.err.println("[WiscSkinBridge] Error transforming " + className + ": " + t.getMessage());
        }

        return null;
    }

    private byte[] transformWiscTextures(String className, byte[] classfileBuffer) {
        boolean property = "com/mojang/authlib/properties/Property".equals(className);
        boolean legacySession = "com/mojang/authlib/yggdrasil/YggdrasilMinecraftSessionService".equals(className);
        boolean session = legacySession
            || "com/mojang/authlib/services/MinecraftServicesSessionService".equals(className);
        boolean urlChecker = legacySession || "com/mojang/authlib/yggdrasil/TextureUrlChecker".equals(className)
            || "com/mojang/authlib/services/MinecraftServicesDiscoveryService".equals(className);
        if (!property && !session && !urlChecker) return null;

        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        cr.accept(new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                if (property && "isSignatureValid".equals(name) && "(Ljava/security/PublicKey;)Z".equals(descriptor)) {
                    return allowVerifiedTexture(mv, "isWiscTextureProperty", "(Ljava/lang/Object;)Z", 0, false);
                }
                int firstArgument = (access & Opcodes.ACC_STATIC) != 0 ? 0 : 1;
                if (urlChecker && "(Ljava/lang/String;)Z".equals(descriptor)
                    && ("isAllowedTextureDomain".equals(name) || "isWhitelistedDomain".equals(name))) {
                    return allowVerifiedTexture(mv, "isWiscTextureUrl", "(Ljava/lang/String;)Z", firstArgument, false);
                }
                if (session && "getPropertySignatureState".equals(name)
                    && "(Lcom/mojang/authlib/properties/Property;)Lcom/mojang/authlib/SignatureState;".equals(descriptor)) {
                    return allowVerifiedTexture(mv, "isWiscTextureProperty", "(Ljava/lang/Object;)Z", firstArgument, true);
                }
                if (session && ("getPackedTextures".equals(name) || "getTextures".equals(name))
                    && descriptor.startsWith("(Lcom/mojang/authlib/GameProfile;")) {
                    return new MethodVisitor(Opcodes.ASM9, mv) {
                        @Override
                        public void visitMethodInsn(int opcode, String owner, String method, String type, boolean isInterface) {
                            boolean readTextures = "com/mojang/authlib/GameProfile".equals(owner)
                                && ("getProperties".equals(method) || "properties".equals(method))
                                && "()Lcom/mojang/authlib/properties/PropertyMap;".equals(type);
                            if (readTextures) super.visitInsn(Opcodes.DUP);
                            super.visitMethodInsn(opcode, owner, method, type, isInterface);
                            if (readTextures) {
                                super.visitInsn(Opcodes.SWAP);
                                super.visitMethodInsn(Opcodes.INVOKESTATIC, "wisc/skinbridge/SkinBridgeHook",
                                    "resolveWiscTextureProperties", "(Ljava/lang/Object;Ljava/lang/Object;)Ljava/lang/Object;", false);
                                super.visitTypeInsn(Opcodes.CHECKCAST, "com/mojang/authlib/properties/PropertyMap");
                            }
                        }
                    };
                }
                return mv;
            }
        }, 0);
        return cw.toByteArray();
    }

    private MethodVisitor allowVerifiedTexture(MethodVisitor mv, String hook, String type, int argument, boolean signatureState) {
        return new MethodVisitor(Opcodes.ASM9, mv) {
            @Override
            public void visitCode() {
                super.visitCode();
                Label originalCheck = new Label();
                super.visitVarInsn(Opcodes.ALOAD, argument);
                super.visitMethodInsn(Opcodes.INVOKESTATIC, "wisc/skinbridge/SkinBridgeHook", hook, type, false);
                super.visitJumpInsn(Opcodes.IFEQ, originalCheck);
                if (signatureState) {
                    super.visitFieldInsn(Opcodes.GETSTATIC, "com/mojang/authlib/SignatureState",
                        "SIGNED", "Lcom/mojang/authlib/SignatureState;");
                    super.visitInsn(Opcodes.ARETURN);
                } else {
                    super.visitInsn(Opcodes.ICONST_1);
                    super.visitInsn(Opcodes.IRETURN);
                }
                super.visitLabel(originalCheck);
                super.visitFrame(Opcodes.F_SAME, 0, null, 0, null);
            }
        };
    }

    private byte[] transformGameProfile(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                // Hook getProperties() (Authlib < 10) and properties() (Authlib 10+ Record)
                if (("getProperties".equals(name) || "properties".equals(name)) && descriptor.endsWith("PropertyMap;")) {
                    return new MethodVisitor(Opcodes.ASM9, mv) {
                        @Override
                        public void visitInsn(int opcode) {
                            if (opcode == Opcodes.ARETURN) {
                                // Stack has: [PropertyMap]
                                super.visitVarInsn(Opcodes.ALOAD, 0); // push [GameProfile]
                                super.visitMethodInsn(Opcodes.INVOKESTATIC,
                                        "wisc/skinbridge/SkinBridgeHook",
                                        "getOrFillProperties",
                                        "(Ljava/lang/Object;Ljava/lang/Object;)Ljava/lang/Object;",
                                        false);
                                super.visitTypeInsn(Opcodes.CHECKCAST, "com/mojang/authlib/properties/PropertyMap");
                            }
                            super.visitInsn(opcode);
                        }
                    };
                }
                return mv;
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed GameProfile properties hook.");
        return cw.toByteArray();
    }

    private byte[] transformProperty(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("isSignatureValid".equals(name) && "(Ljava/security/PublicKey;)Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 2);
                    mv.visitEnd();
                    return null;
                }
                if ("hasSignature".equals(name) && "()Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 1);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed Property signature check.");
        return cw.toByteArray();
    }

    private byte[] transformTextureUrlChecker(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("isAllowedTextureDomain".equals(name) && "(Ljava/lang/String;)Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 1);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed TextureUrlChecker domain whitelist.");
        return cw.toByteArray();
    }

    private byte[] transformDiscoveryService(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("isAllowedTextureDomain".equals(name) && "(Ljava/lang/String;)Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 2);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed MinecraftServicesDiscoveryService domain whitelist.");
        return cw.toByteArray();
    }

    private byte[] transformServicesSessionService(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("getPropertySignatureState".equals(name) && descriptor.endsWith("Lcom/mojang/authlib/SignatureState;")) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitFieldInsn(Opcodes.GETSTATIC, "com/mojang/authlib/SignatureState", "SIGNED", "Lcom/mojang/authlib/SignatureState;");
                    mv.visitInsn(Opcodes.ARETURN);
                    mv.visitMaxs(1, 2);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed MinecraftServicesSessionService signature bypass.");
        return cw.toByteArray();
    }

    private byte[] transformProfileTextures(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("signatureState".equals(name) && "()Lcom/mojang/authlib/SignatureState;".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitFieldInsn(Opcodes.GETSTATIC, "com/mojang/authlib/SignatureState", "SIGNED", "Lcom/mojang/authlib/SignatureState;");
                    mv.visitInsn(Opcodes.ARETURN);
                    mv.visitMaxs(1, 1);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed MinecraftProfileTextures signature bypass.");
        return cw.toByteArray();
    }

    private byte[] transformPlayerSkin(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("secure".equals(name) && "()Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 1);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed PlayerSkin secure check.");
        return cw.toByteArray();
    }

    private byte[] transformLegacySessionService(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("isWhitelistedDomain".equals(name) && "(Ljava/lang/String;)Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 1);
                    mv.visitEnd();
                    return null;
                }
                if ("getPropertySignatureState".equals(name) && descriptor.endsWith("Lcom/mojang/authlib/SignatureState;")) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitFieldInsn(Opcodes.GETSTATIC, "com/mojang/authlib/SignatureState", "SIGNED", "Lcom/mojang/authlib/SignatureState;");
                    mv.visitInsn(Opcodes.ARETURN);
                    mv.visitMaxs(1, 2);
                    mv.visitEnd();
                    return null;
                }
                if ("getTextures".equals(name) && descriptor.startsWith("(Lcom/mojang/authlib/GameProfile;Z)")) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    return new MethodVisitor(Opcodes.ASM9, mv) {
                        @Override
                        public void visitCode() {
                            super.visitCode();
                            super.visitInsn(Opcodes.ICONST_0);
                            super.visitVarInsn(Opcodes.ISTORE, 2);
                        }
                    };
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed YggdrasilMinecraftSessionService.");
        return cw.toByteArray();
    }

    private byte[] transformAuthlibInjectorWhitelist(byte[] classfileBuffer) {
        ClassReader cr = new ClassReader(classfileBuffer);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                if ("isWhitelistedDomain".equals(name) && "(Ljava/lang/String;)Z".equals(descriptor)) {
                    MethodVisitor mv = super.visitMethod(access, name, descriptor, signature, exceptions);
                    mv.visitCode();
                    mv.visitInsn(Opcodes.ICONST_1);
                    mv.visitInsn(Opcodes.IRETURN);
                    mv.visitMaxs(1, 1);
                    mv.visitEnd();
                    return null;
                }
                return super.visitMethod(access, name, descriptor, signature, exceptions);
            }
        };
        cr.accept(cv, 0);
        System.out.println("[WiscSkinBridge] Successfully transformed Authlib-Injector whitelist.");
        return cw.toByteArray();
    }
}
