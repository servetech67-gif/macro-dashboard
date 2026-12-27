package com.servetech.macromonitor;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.Base64;
import java.util.zip.GZIPInputStream;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/** vault.py가 잠근 봉투(nonce 12바이트 + AES-256-GCM 암호문, 속은 gzip)를 연다. */
final class Vault {
    private Vault() {}

    static String open(String key, String box, String use) throws GeneralSecurityException, IOException {
        byte[] b = Base64.getDecoder().decode(box);
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE, new SecretKeySpec(Base64.getDecoder().decode(key), "AES"), new GCMParameterSpec(128, b, 0, 12));
        c.updateAAD(use.getBytes(StandardCharsets.UTF_8));
        try (InputStream in = new GZIPInputStream(new ByteArrayInputStream(c.doFinal(b, 12, b.length - 12)))) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }
}
