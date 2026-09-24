const { app, BrowserWindow } = require('electron');
const fs = require('fs');
const path = require('path');

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    width: 1024,
    height: 1024,
    show: false,
    transparent: true,
    frame: false,
    webPreferences: {
      offscreen: true,
    },
  });

  const logoBase64 = fs.readFileSync(path.resolve(__dirname, '../desktop/src/renderer/src/assets/logo/ocean-light.png')).toString('base64');
  const logoDataUrl = `data:image/png;base64,${logoBase64}`;

  // Apple macOS Big Sur+ Icon Template:
  // Canvas: 1024x1024
  // Squircle: 824x824 centered at (100, 100), rx=185
  // Ambient + key drop shadow below
  // Subtle gradient and specular top rim
  const html = `<!DOCTYPE html>
  <html>
  <head>
    <style>
      * { margin: 0; padding: 0; box-sizing: border-box; }
      body { width: 1024px; height: 1024px; background: transparent; overflow: hidden; }
      svg { width: 1024px; height: 1024px; display: block; }
    </style>
  </head>
  <body>
    <svg viewBox="0 0 1024 1024" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <!-- Apple-spec icon drop shadow -->
        <filter id="squircle-shadow" x="-20%" y="-20%" width="150%" height="150%">
          <feDropShadow dx="0" dy="18" stdDeviation="20" flood-color="#000000" flood-opacity="0.38" />
          <feDropShadow dx="0" dy="6" stdDeviation="8" flood-color="#000000" flood-opacity="0.22" />
        </filter>

        <!-- Dark ocean tile gradient -->
        <linearGradient id="tile-bg" x1="50%" y1="0%" x2="50%" y2="100%">
          <stop offset="0%" stop-color="#0f1b2d" />
          <stop offset="100%" stop-color="#040810" />
        </linearGradient>

        <!-- Specular rim highlight gradient -->
        <linearGradient id="rim-gradient" x1="50%" y1="0%" x2="50%" y2="100%">
          <stop offset="0%" stop-color="#ffffff" stop-opacity="0.22" />
          <stop offset="40%" stop-color="#ffffff" stop-opacity="0.06" />
          <stop offset="100%" stop-color="#ffffff" stop-opacity="0.0" />
        </linearGradient>

        <clipPath id="squircle-clip">
          <rect x="100" y="100" width="824" height="824" rx="185" ry="185" />
        </clipPath>
      </defs>

      <!-- Main Squircle with Drop Shadow -->
      <rect x="100" y="100" width="824" height="824" rx="185" ry="185" fill="url(#tile-bg)" filter="url(#squircle-shadow)" />

      <!-- Clipped contents: subtle lighting and logo -->
      <g clip-path="url(#squircle-clip)">
        <!-- Centered Dylen Emblem -->
        <image href="${logoDataUrl}" x="162" y="162" width="700" height="700" preserveAspectRatio="xMidYMid meet" />

        <!-- Top specular highlight / bevel -->
        <rect x="100" y="100" width="824" height="824" rx="185" ry="185" fill="none" stroke="url(#rim-gradient)" stroke-width="2.5" />
      </g>
    </svg>
  </body>
  </html>`;

  await win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);

  // Wait a moment for layout/rendering
  await new Promise((r) => setTimeout(r, 600));

  const image = await win.webContents.capturePage({ x: 0, y: 0, width: 1024, height: 1024 });
  const pngBuffer = image.toPNG();
  const outputPath = path.resolve(__dirname, 'test_mac_squircle.png');
  fs.writeFileSync(outputPath, pngBuffer);
  console.log(`Rendered icon to ${outputPath} (${pngBuffer.length} bytes)`);

  app.quit();
});
