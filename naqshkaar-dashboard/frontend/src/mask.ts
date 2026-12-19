// Brushing on a mask: plain arithmetic on pixels, so it can be tested without a canvas.

/** The mask file as it is kept on the server is grey: white is product. The editor draws with transparency. */
export function greyToAlpha(pixels: Uint8ClampedArray): void {
  for (let i = 0; i < pixels.length; i += 4) {
    pixels[i + 3] = pixels[i];
    pixels[i] = pixels[i + 1] = pixels[i + 2] = 255;
  }
}

/** Where a pointer is on the picture, when the canvas is shown smaller and centred (object-fit: contain). */
export function toPicture(
  pointer: { x: number; y: number }, shown: { left: number; top: number; width: number; height: number },
  picture: { width: number; height: number },
): { x: number; y: number; scale: number } {
  const scale = Math.min(shown.width / picture.width, shown.height / picture.height) || 1;
  const left = shown.left + (shown.width - picture.width * scale) / 2;
  const top = shown.top + (shown.height - picture.height * scale) / 2;
  return { x: (pointer.x - left) / scale, y: (pointer.y - top) / scale, scale };
}

/** The size to edit at: large enough to be exact, small enough to be smooth. */
export function editSize(width: number, height: number, longest = 1600): { width: number; height: number } {
  const f = Math.min(1, longest / Math.max(width, height));
  return { width: Math.round(width * f), height: Math.round(height * f) };
}
