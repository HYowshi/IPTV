package com.phimtv.nativeapp.data

data class Channel(
    val id: String,
    val name: String,
    val group: String,
    val logoUrl: String?,
    val streamUrl: String,
    val headers: Map<String, String> = emptyMap(),
    val unsupportedReason: String? = null,
)
