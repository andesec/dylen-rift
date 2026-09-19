const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

if (process.platform !== 'darwin') {
  process.exit(0);
}

try {
  const electronAppDir = path.resolve(__dirname, '../node_modules/electron/dist/Electron.app');
  const plistPath = path.join(electronAppDir, 'Contents/Info.plist');
  const resourcesDir = path.join(electronAppDir, 'Contents/Resources');
  const buildDir = path.resolve(__dirname, '../build');
  const iconIcnsPath = path.join(buildDir, 'icon.icns');

  if (fs.existsSync(plistPath)) {
    let content = fs.readFileSync(plistPath, 'utf8');
    content = content.replace(
      /<key>CFBundleDisplayName<\/key>\s*<string>[^<]*<\/string>/,
      '<key>CFBundleDisplayName</key>\n\t<string>Dylen Pen Tester</string>'
    );
    content = content.replace(
      /<key>CFBundleName<\/key>\s*<string>[^<]*<\/string>/,
      '<key>CFBundleName</key>\n\t<string>Dylen Pen Tester</string>'
    );
    fs.writeFileSync(plistPath, content, 'utf8');
  }

  // Ensure icns is in Resources
  if (fs.existsSync(iconIcnsPath) && fs.existsSync(resourcesDir)) {
    fs.copyFileSync(iconIcnsPath, path.join(resourcesDir, 'electron.icns'));
  }

  // Touch Electron.app and notify macOS LaunchServices to refresh bundle name & icon
  try {
    execSync(`touch "${electronAppDir}"`);
    const lsregister = '/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister';
    if (fs.existsSync(lsregister)) {
      execSync(`"${lsregister}" -f "${electronAppDir}"`);
    }
  } catch {}
} catch (err) {
  // Gracefully log without breaking dev startup
  console.warn('[prep-mac] Warning during mac prep:', err.message);
}

