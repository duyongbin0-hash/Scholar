#!/bin/bash
# Builds Scholar.apk with open-source tools only (Debian aapt2/zipalign/apksigner, R8, android-all).
# TOOLS must hold root/ (unpacked .debs), r8.jar and android.jar. KEY is the signing keystore.
set -euo pipefail
T=${TOOLS:?}; KEY=${KEY:?}; PASS=${PASS_FILE:?}
L=$T/root/usr/lib; B=$L/android-sdk/build-tools/debian
export LD_LIBRARY_PATH=$L/x86_64-linux-gnu/android:$L/x86_64-linux-gnu:$L/p7zip:$L:$T/root/lib/x86_64-linux-gnu
rm -rf out; mkdir -p out/classes out/dex
"$B/aapt2" compile --dir res -o out/res.zip
"$B/aapt2" link -I "$T/android.jar" --manifest AndroidManifest.xml --java out/gen -o out/base.apk out/res.zip
javac -nowarn -encoding UTF-8 --release 11 -classpath "$T/android.jar" -d out/classes $(find src out/gen -name "*.java")
java -cp "$T/r8.jar" com.android.tools.r8.D8 --release --min-api 29 --lib "$T/android.jar" --lib "$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")" --output out/dex $(find out/classes -name "*.class")
python3 -c "import zipfile; z=zipfile.ZipFile('out/base.apk','a',zipfile.ZIP_DEFLATED); z.write('out/dex/classes.dex','classes.dex'); z.close()"
"$B/zipalign" -f -p 4 out/base.apk out/aligned.apk
java -jar "$T/root/usr/share/java/apksigner.jar" sign --ks "$KEY" --ks-pass "file:$PASS" --out out/Scholar.apk out/aligned.apk
java -jar "$T/root/usr/share/java/apksigner.jar" verify --verbose --print-certs --min-sdk-version 29 out/Scholar.apk | grep -vi "public key"
"$B/aapt2" dump badging out/Scholar.apk | grep -E "^(package|sdkVersion|targetSdk|uses-permission|application:|launchable)"
ls -la out/Scholar.apk
