[app]
title = Notering
package.name = notering
package.domain = org.notering
source.dir = ..
source.include_exts = py,kv,txt,json
version = 1.0.0
requirements = python3,kivy==2.3.1
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,ACCESS_NETWORK_STATE,ACCESS_WIFI_STATE,CHANGE_WIFI_MULTICAST_STATE
android.api = 36
android.minapi = 24
android.ndk = 29
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
android.release_artifact = apk
p4a.branch = develop

[buildozer]
log_level = 2
warn_on_root = 1
