package com.phimtv.nativeapp.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import com.phimtv.nativeapp.R
import java.util.Locale
import kotlin.math.roundToInt

/** Plain channel text for missing artwork; it does not imitate a broadcaster logo. */
class ChannelMonogramDrawable(context: Context, name: String) : Drawable() {
    private val density = context.resources.displayMetrics.density
    private val label = compactName(name)
    private val metrics = Paint.FontMetrics()
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = context.getColor(R.color.tv_accent)
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        textAlign = Paint.Align.CENTER
    }
    private var centerX = 0f
    private var baseline = 0f

    override fun getIntrinsicWidth() = (80f * density).roundToInt().coerceAtLeast(1)
    override fun getIntrinsicHeight() = (42f * density).roundToInt().coerceAtLeast(1)

    override fun onBoundsChange(bounds: Rect) {
        super.onBoundsChange(bounds)
        paint.textSize = 100f
        paint.getFontMetrics(metrics)
        val widthScale = bounds.width() * 0.90f / paint.measureText(label).coerceAtLeast(1f)
        val heightScale = bounds.height() * 0.72f / (metrics.descent - metrics.ascent).coerceAtLeast(1f)
        paint.textSize = minOf(24f * density, 100f * minOf(widthScale, heightScale)).coerceAtLeast(1f)
        paint.getFontMetrics(metrics)
        centerX = bounds.exactCenterX()
        baseline = bounds.exactCenterY() - (metrics.ascent + metrics.descent) / 2f
    }

    override fun draw(canvas: Canvas) {
        if (!bounds.isEmpty && paint.alpha != 0) canvas.drawText(label, centerX, baseline, paint)
    }

    override fun setAlpha(alpha: Int) {
        if (paint.alpha != alpha) {
            paint.alpha = alpha
            invalidateSelf()
        }
    }

    override fun getAlpha() = paint.alpha

    override fun setColorFilter(colorFilter: ColorFilter?) {
        paint.colorFilter = colorFilter
        invalidateSelf()
    }

    @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
    override fun getOpacity() = PixelFormat.TRANSLUCENT

    companion object {
        private val qualitySuffix = Regex(
            """(?:[\s._/\-]*(?:\(\s*|\[\s*)?(?:FULL\s*HD|FHD|UHD|HD|SD|4K)(?:\s*\)|\s*\])?)+\s*$""",
            RegexOption.IGNORE_CASE,
        )
        private val wordSeparator = Regex("""[^\p{L}\p{N}]+""")

        private fun compactName(name: String): String {
            val stripped = name.trim().replace(qualitySuffix, "").trim()
            val tokens = stripped.uppercase(Locale.ROOT).split(wordSeparator).filter { it.isNotEmpty() }
            val joined = tokens.joinToString("")
            if (joined.isEmpty()) return "TV"
            if (joined.codePointCount(0, joined.length) <= 8) return joined
            val compact = if (tokens.size > 1) {
                buildString { tokens.take(8).forEach { appendCodePoint(it.codePointAt(0)) } }
            } else joined
            return compact.substring(0, compact.offsetByCodePoints(0, minOf(8, compact.codePointCount(0, compact.length))))
        }
    }
}
