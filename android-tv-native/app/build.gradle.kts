plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Bundle the same curated catalog used by the daily GitHub refresh.
// Only directive/attribute names are inspected; protection payloads are discarded.
val bundledPlaylistSources = listOf("app_channels.m3u")
    .map { rootProject.projectDir.parentFile.resolve(it) }
val bundledPlaylistAssets = layout.buildDirectory.dir("generated/playlistAssets")
val generateBundledPlaylist by tasks.registering {
    inputs.files(bundledPlaylistSources)
    outputs.dir(bundledPlaylistAssets)

    doLast {
        val protectionName = Regex(
            "(^|[-_.])(drm|license|licence|key|keys|encryption)([-_.]|$)",
            RegexOption.IGNORE_CASE,
        )
        val attribute = Regex("(?<!\\S)([A-Za-z0-9_.-]+)\\s*=\\s*(\"[^\"]*\"|'[^']*'|[^\\s,]*)")
        val marker = "#EXTDRM:unsupported"
        val output = bundledPlaylistAssets.get().file("channels.m3u").asFile
        output.parentFile.mkdirs()
        output.bufferedWriter(Charsets.UTF_8).use { writer ->
            writer.appendLine("#EXTM3U")
            for (source in bundledPlaylistSources) {
                val lines = source.readText(Charsets.UTF_8).removePrefix("\uFEFF").lineSequence().toList()
                // HLS key declarations apply to the entire source, regardless of
                // where they occur. Retain that warning without retaining payloads.
                val sourceIsProtected = lines.any { raw ->
                    raw.trim().substringBefore(':').substringBefore('=').uppercase() in
                        setOf("#EXT-X-KEY", "#EXT-X-SESSION-KEY")
                }
                for (raw in lines) {
                    val line = raw.trim()
                    if (line.isEmpty()) continue
                    val tag = line.substringBefore(':').substringBefore('=').uppercase()
                    if (tag == "#EXTM3U") continue
                    if (tag == "#EXTINF") {
                        // Find the metadata/name boundary without splitting commas
                        // inside quoted attributes or changing the displayed name.
                        var quote: Char? = null
                        val separator = line.indexOfFirst { char ->
                            when {
                                quote != null -> {
                                    if (char == quote) quote = null
                                    false
                                }
                                char == '\"' || char == '\'' -> {
                                    quote = char
                                    false
                                }
                                else -> char == ','
                            }
                        }.let { if (it < 0) line.length else it }
                        var removedProtection = false
                        val info = attribute.replace(line.substring(0, separator)) { match ->
                            if (protectionName.containsMatchIn(match.groupValues[1])) {
                                removedProtection = true
                                ""
                            } else match.value
                        }
                        writer.appendLine(info + line.substring(separator))
                        if (removedProtection) writer.appendLine(marker)
                    } else if (line.startsWith('#')) {
                        val optionName = if (tag == "#KODIPROP" || tag == "#EXTVLCOPT") {
                            line.substringAfter(':', "").substringBefore('=').trim()
                        } else ""
                        val isProtection = protectionName.containsMatchIn(tag.removePrefix("#")) ||
                            tag in setOf("#EXTDRM", "#EXTLICENSE", "#EXTLICENCE", "#EXTKEY") ||
                            protectionName.containsMatchIn(optionName)
                        writer.appendLine(if (isProtection) marker else raw)
                    } else {
                        if (sourceIsProtected) writer.appendLine(marker)
                        writer.appendLine(raw)
                    }
                }
            }
        }
    }
}

android {
    namespace = "com.phimtv.nativeapp"
    compileSdk = 36
    buildToolsVersion = "36.0.0"
    sourceSets.getByName("main").assets.srcDir(bundledPlaylistAssets)
    defaultConfig {
        applicationId = "com.phimtv.nativeapp"
        minSdk = 24
        targetSdk = 36
        versionCode = 3
        versionName = "0.2.0-tv"
    }
    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
        create("benchmark") {
            initWith(getByName("release"))
            signingConfig = signingConfigs.getByName("debug")
            matchingFallbacks += "release"
            versionNameSuffix = "-benchmark"
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint { abortOnError = true }
    testOptions {
        unitTests.isIncludeAndroidResources = true
        unitTests.all { it.systemProperty("phimtv.playlistSourceRoot", rootProject.projectDir.parentFile.absolutePath) }
    }
}
tasks.named("preBuild").configure { dependsOn(generateBundledPlaylist) }
kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}
dependencies {
    implementation("androidx.activity:activity-ktx:1.10.1")
    implementation("androidx.recyclerview:recyclerview:1.4.0")
    implementation("androidx.constraintlayout:constraintlayout:2.2.1")
    val media3 = "1.11.2"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-exoplayer-hls:$media3")
    implementation("androidx.media3:media3-exoplayer-dash:$media3")
    implementation("androidx.media3:media3-ui:$media3")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.16.1")
}
