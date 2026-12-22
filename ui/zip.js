// Packs several output files into one .zip (stored, not compressed: renders are already compressed),
// so a 200-frame render is one download instead of 200.

const CRC = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let i = 0; i < 8; i++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n;
});
function crc32(parts) {
  let crc = ~0;
  for (const part of parts) for (let i = 0; i < part.length; i++) crc = CRC[(crc ^ part[i]) & 255] ^ (crc >>> 8);
  return ~crc >>> 0;
}

/** Little-endian fields: [bytes, value] pairs. */
function record(...fields) {
  const view = new DataView(new ArrayBuffer(fields.reduce((sum, [bytes]) => sum + bytes, 0)));
  let at = 0;
  for (const [bytes, value] of fields) {
    if (bytes === 4) view.setUint32(at, value, true); else view.setUint16(at, value, true);
    at += bytes;
  }
  return view.buffer;
}

/** files: [{ name, parts: Uint8Array[] }] */
export function zip(files, now = new Date()) {
  const time = (now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1);
  const date = ((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate();
  const body = [], index = [];
  let offset = 0, indexSize = 0;
  for (const { name, parts } of files) {
    const label = new TextEncoder().encode(name), bytes = parts.reduce((sum, part) => sum + part.length, 0);
    // version 2.0, UTF-8 names, stored
    const common = [[2, 20], [2, 0x0800], [2, 0], [2, time], [2, date], [4, crc32(parts)], [4, bytes], [4, bytes], [2, label.length], [2, 0]];
    body.push(record([4, 0x04034b50], ...common), label, ...parts);
    index.push(record([4, 0x02014b50], [2, 20], ...common, [2, 0], [2, 0], [2, 0], [4, 0], [4, offset]), label);
    offset += 30 + label.length + bytes;
    indexSize += 46 + label.length;
  }
  const end = record([4, 0x06054b50], [2, 0], [2, 0], [2, files.length], [2, files.length], [4, indexSize], [4, offset], [2, 0]);
  return new Blob([...body, ...index, end], { type: "application/zip" });
}
