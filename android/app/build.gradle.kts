plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "io.github.wayngit.jbl770nc"
    compileSdk = 35

    defaultConfig {
        applicationId = "io.github.wayngit.jbl770nc"
        minSdk = 26
        targetSdk = 35
        versionCode = 3
        versionName = "1.1.2"
    }

    signingConfigs {
        create("release") {
            val ksPath = System.getenv("JBL_KEYSTORE_PATH") ?: "jbl770nc-release.jks"
            val ksFile = file(ksPath)
            if (ksFile.exists()) {
                storeFile = ksFile
                storePassword = System.getenv("JBL_KEYSTORE_PASS") ?: "jbl770ncrelease"
                keyAlias = System.getenv("JBL_KEY_ALIAS") ?: "jbl770nc"
                keyPassword = System.getenv("JBL_KEY_PASS") ?: "jbl770ncrelease"
            } else {
                val dbg = getByName("debug")
                storeFile = dbg.storeFile
                storePassword = dbg.storePassword
                keyAlias = dbg.keyAlias
                keyPassword = dbg.keyPassword
            }
        }
    }

    buildFeatures {
        buildConfig = true
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.getByName("release")
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

val syncWebAssets by tasks.registering(Sync::class) {
    from(rootProject.file("../web")) {
        include("index.html", "assets/fonts/*", "assets/*.png", "assets/*.svg")
    }
    into(file("src/main/assets/web"))
}

tasks.named("preBuild") {
    dependsOn(syncWebAssets)
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.webkit:webkit:1.12.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    testImplementation("junit:junit:4.13.2")
}

