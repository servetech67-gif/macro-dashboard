plugins {
    id("com.android.application") version "9.5.3"
}

val build = (System.getenv("VERSION_CODE") ?: "1").toInt()
val keystore: String? = System.getenv("KEYSTORE_FILE")

android {
    namespace = "com.servetech.macromonitor"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.servetech.macromonitor"
        minSdk = 26
        targetSdk = 36
        versionCode = build
        versionName = "1.0.$build"
    }

    signingConfigs {
        if (keystore != null) {
            create("release") {
                storeFile = file(keystore)
                storeType = "PKCS12"
                storePassword = System.getenv("KEYSTORE_PASSWORD")
                keyAlias = "macromonitor"
                keyPassword = System.getenv("KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.findByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("androidx.work:work-runtime:2.12.0")
    implementation("androidx.swiperefreshlayout:swiperefreshlayout:1.2.0")
}
