package com.phimtv.nativeapp.ui

import android.content.Context
import android.util.AttributeSet
import android.view.KeyEvent
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.PlayerView

/** Receives keys before controller descendants, so LEFT always returns to the channel rail. */
@UnstableApi
class RemotePlayerView @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) : PlayerView(context, attrs) {
    var navigateLeft: (() -> Boolean)? = null
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.action == KeyEvent.ACTION_DOWN && event.keyCode == KeyEvent.KEYCODE_DPAD_LEFT &&
            navigateLeft?.invoke() == true) return true
        return super.dispatchKeyEvent(event)
    }
}
