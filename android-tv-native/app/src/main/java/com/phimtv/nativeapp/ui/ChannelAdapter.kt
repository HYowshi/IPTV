package com.phimtv.nativeapp.ui

import android.view.KeyEvent
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.TextView
import androidx.recyclerview.widget.DiffUtil
import androidx.recyclerview.widget.ListAdapter
import androidx.recyclerview.widget.RecyclerView
import com.phimtv.nativeapp.R
import com.phimtv.nativeapp.data.Channel
import kotlin.math.roundToInt

class ChannelAdapter(
    private val logos: LogoLoader,
    private val onSelect: (Channel) -> Unit,
    private val onMoveRight: () -> Unit,
    private val onFocus: (Channel) -> Unit = {},
) : ListAdapter<Channel, ChannelAdapter.Holder>(object : DiffUtil.ItemCallback<Channel>() {
    override fun areItemsTheSame(oldItem: Channel, newItem: Channel) = oldItem.id == newItem.id
    override fun areContentsTheSame(oldItem: Channel, newItem: Channel) = oldItem == newItem
}) {
    var gridMode: Boolean = false
        set(value) {
            if (field == value) return
            field = value
            notifyDataSetChanged()
        }
    var selectedId: String? = null
        set(value) {
            val old = currentList.indexOfFirst { it.id == field }
            field = value
            val new = currentList.indexOfFirst { it.id == value }
            if (old >= 0) notifyItemChanged(old, "selection")
            if (new >= 0) notifyItemChanged(new, "selection")
        }
    class Holder(view: View) : RecyclerView.ViewHolder(view) {
        val logo: ImageView = view.findViewById(R.id.channel_logo)
        val name: TextView = view.findViewById(R.id.channel_name)
        val group: TextView = view.findViewById(R.id.channel_group)
        val playing: ImageView = view.findViewById(R.id.playing_marker)
    }
    override fun getItemViewType(position: Int): Int = if (gridMode) 1 else 0

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): Holder {
        val layout = if (viewType == 1) R.layout.channel_card else R.layout.channel_row
        val holder = Holder(LayoutInflater.from(parent.context).inflate(layout, parent, false))
        val metrics = parent.resources.displayMetrics
        val extraHeightDp = (parent.resources.configuration.fontScale - 1f).coerceAtLeast(0f) * 60f
        holder.itemView.layoutParams.height = (((if (viewType == 1) 112f else 68f) + extraHeightDp) * metrics.density).roundToInt()
        holder.itemView.setOnClickListener {
            val position = holder.bindingAdapterPosition
            if (position != RecyclerView.NO_POSITION) onSelect(getItem(position))
        }
        holder.itemView.setOnFocusChangeListener { _, hasFocus ->
            val position = holder.bindingAdapterPosition
            if (hasFocus && position != RecyclerView.NO_POSITION) onFocus(getItem(position))
        }
        holder.itemView.setOnKeyListener { _, keyCode, event ->
            if (!gridMode && keyCode == KeyEvent.KEYCODE_DPAD_RIGHT && event.action == KeyEvent.ACTION_DOWN) {
                onMoveRight()
                true
            } else false
        }
        return holder
    }
    override fun onBindViewHolder(holder: Holder, position: Int) {
        val channel = getItem(position)
        holder.name.text = channel.name
        holder.group.text = if (channel.unsupportedReason != null) {
            holder.itemView.context.getString(R.string.unavailable_channel)
        } else channel.group
        holder.itemView.isActivated = channel.id == selectedId
        holder.playing.visibility = if (channel.id == selectedId) View.VISIBLE else View.GONE
        holder.itemView.contentDescription = holder.itemView.context.getString(R.string.channel_description, channel.name, holder.group.text)
        logos.load(holder.logo, channel.logoUrl, ChannelMonogramDrawable(holder.itemView.context, channel.name))
    }
    override fun onBindViewHolder(holder: Holder, position: Int, payloads: MutableList<Any>) {
        if (payloads.isNotEmpty()) {
            holder.itemView.isActivated = getItem(position).id == selectedId
            holder.playing.visibility = if (getItem(position).id == selectedId) View.VISIBLE else View.GONE
        }
        else onBindViewHolder(holder, position)
    }
    override fun onViewRecycled(holder: Holder) {
        logos.clear(holder.logo)
        super.onViewRecycled(holder)
    }
}
