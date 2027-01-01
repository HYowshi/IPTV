Generated test fixture: six seconds of solid black 160x90 video at 15 fps.
No audio, copied footage, external stream, DRM, or protected media is present.
Generated with FFmpeg 8.1, using only its lavfi color generator:

ffmpeg -f lavfi -i color=c=black:s=160x90:r=15:d=6 -an -c:v libx264 -profile:v baseline -pix_fmt yuv420p -g 30 -keyint_min 30 -sc_threshold 0 -hls_time 2 -hls_list_size 0 -hls_segment_filename clip%03d.ts -f hls video.m3u8

master.m3u8 is a hand-written single-variant HLS master. Tests serve the same
master from both a normal .m3u8 path and an extensionless /live path.
Only the HTTP server in PlaybackIntegrationTest binds to 127.0.0.1 and reads
these resources. The tests do not contact any bundled playlist source.
Robolectric source preparation does not prove actual hardware decoding.
