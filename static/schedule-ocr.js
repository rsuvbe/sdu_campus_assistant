"use strict";

/* Reading a timetable off a screenshot of the student portal's "Course Schedule"
   (US17): days across, hours down, each hour a cell with

       INF 304  [04-P]  (teacher icon)
       (house icon): F202

   Everything runs in the browser: tesseract.js reads the words, this file finds
   the table and puts each word in its cell. Nothing is sent anywhere.

   The steps, each a pure function so they can be checked outside a browser:
     findGrid(img)            the table's lines, from the portal's yellow borders
     prepare(img, scale)      a bigger black-on-white copy for the OCR, icons wiped out
     readTable(words, grid)   the words, cell by cell, into classes
   `img` is anything shaped like ImageData: { width, height, data (RGBA) }. */

(function (root) {
  const DAY_KEYS = { mo: 0, tu: 1, we: 2, th: 3, fr: 4, sa: 5, su: 6,
                     mon: 0, tue: 1, wed: 2, thu: 3, fri: 4, sat: 5, sun: 6 };

  const px = (img, x, y) => {
    const i = (y * img.width + x) * 4;
    return [img.data[i], img.data[i + 1], img.data[i + 2]];
  };

  /* The portal draws its table in one warm yellow, (250, 209, 99). On a phone the
     portal is zoomed out, and a line one pixel wide is blended with what is round
     it: by white it comes out a pale yellow, (233, 233, 209), by the hours' blue
     a grey green, (221, 227, 213). So a border is the yellow, or a thin line of
     its own: lighter than writing, darker than the pixels on both sides of it,
     and not as blue as it is red and green (the portal's grey rules and its blue
     fills are). `side(k)` is the pixel k away across the line, on one side or the
     other (k < 0): a line blurred two or three pixels wide (a screenshot made
     larger) is still darker than what is a little further out. */
  const lum = (p) => (p[0] + p[1] + p[2]) / 3;
  const isYellow = (r, g, b) => r > 215 && g > 165 && g < 235 && b < 160 && r - b > 80;
  const isLine = (p, side) => {
    if (isYellow(...p)) return true;
    const l = lum(p);
    if (!(l > 150 && l < 247 && p[2] <= Math.min(p[0], p[1]) - 3)) return false;
    // the picture's edge counts as lighter: a table cut close to it keeps its border
    const lighter = (sign) => [2, 3, 4].some((k) => { const q = side(sign * k); return !q || lum(q) - l >= 6; });
    return lighter(1) && lighter(-1);
  };

  /* Where a long run of line pixels crosses: the x of every column border and
     the y of every row border. A border is a line that runs across most of the
     table, so text and icons never count as one. */
  function findGrid(img) {
    const { width: w, height: h } = img;
    const colHits = new Array(w).fill(0);
    const rowHits = new Array(h).fill(0);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const p = px(img, x, y);
        // a column's border is thin across x, a row's across y
        if (isLine(p, (k) => (x + k >= 0 && x + k < w ? px(img, x + k, y) : null))) colHits[x]++;
        if (isLine(p, (k) => (y + k >= 0 && y + k < h ? px(img, x, y + k) : null))) rowHits[y]++;
      }
    }
    const peaks = (hits, min) => {
      const out = [];
      hits.forEach((n, i) => {
        if (n < min) return;
        // a border drawn two pixels wide is one border
        if (out.length && i - out[out.length - 1].end <= 2) { out[out.length - 1].end = i; return; }
        out.push({ start: i, end: i });
      });
      return out.map((p) => (p.start + p.end) / 2);
    };
    /* The table's borders all run its whole height (or width), so a border is a
       line about as long as the longest one. On a phone the table is only a part
       of a tall screenshot, so it can't be measured against the picture; a few
       yellowish pixels of a photo or an icon never add up to that. */
    const long = (hits, side) => Math.max(side / 8, 0.55 * Math.max(...hits));
    const xs = evenly(peaks(colHits, long(colHits, h)));
    const ys = evenly(peaks(rowHits, long(rowHits, w)));
    return xs.length >= 3 && ys.length >= 3 ? { xs, ys } : null;
  }

  /* The portal's hours are all one height and its days one width. A border the
     screenshot blurred away leaves a gap two or three of them wide: it is put
     back, the gap shared out evenly. */
  function evenly(lines) {
    if (lines.length < 4) return lines;
    const gaps = lines.slice(1).map((v, i) => v - lines[i]).sort((a, b) => a - b);
    const step = gaps[gaps.length >> 1];
    const out = [lines[0]];
    for (let i = 1; i < lines.length; i++) {
      const n = Math.round((lines[i] - lines[i - 1]) / step);
      if (n >= 2 && n <= 4 && Math.abs(lines[i] - lines[i - 1] - n * step) < step * 0.15) {
        for (let k = 1; k < n; k++) out.push(lines[i - 1] + (lines[i] - lines[i - 1]) * k / n);
      }
      out.push(lines[i]);
    }
    return out;
  }

  /* A copy `scale` times larger where text is black and the rest is white. The
     portal writes in blue (the course) and grey (the group, the room, the hours);
     the house and the teacher are coloured pictures, and go, so that "I 301"
     isn't read as "A:1301". */
  /* Every pixel's ink, once: a picture read at two sizes needs it twice. */
  function inkMap(img) {
    const { width: w, height: h } = img;
    const ink = new Float32Array(w * h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) ink[y * w + x] = inkAt(img, x, y);
    return ink;
  }

  function prepare(img, scale, inks = inkMap(img)) {
    const { width: w, height: h } = img;
    const W = Math.round(w * scale), H = Math.round(h * scale);
    const out = new Uint8ClampedArray(W * H * 4);
    for (let Y = 0; Y < H; Y++) {
      const sy = Math.min(h - 1.001, Math.max(0, (Y + 0.5) / scale - 0.5));
      const y0 = Math.floor(sy), fy = sy - y0;
      for (let X = 0; X < W; X++) {
        const sx = Math.min(w - 1.001, Math.max(0, (X + 0.5) / scale - 0.5));
        const x0 = Math.floor(sx), fx = sx - x0;
        let ink = 0;
        // bilinear over the four neighbours' ink, so the letters stay smooth
        for (const [dx, dy, wt] of [[0, 0, (1 - fx) * (1 - fy)], [1, 0, fx * (1 - fy)],
                                    [0, 1, (1 - fx) * fy], [1, 1, fx * fy]]) {
          ink += wt * inks[Math.min(h - 1, Math.max(0, y0 + dy)) * w + Math.min(w - 1, Math.max(0, x0 + dx))];
        }
        // shades, not black and white: the reader draws its own line between
        // letter and paper, and a blurred letter keeps its shape in grey
        const v = Math.round(255 * (1 - Math.min(1, ink / 0.6)));
        const o = (Y * W + X) * 4;
        out[o] = out[o + 1] = out[o + 2] = v;
        out[o + 3] = 255;
      }
    }
    return { width: W, height: H, data: out };
  }

  /* How much a pixel looks like writing, 0..1: grey from black to mid grey, or
     the portal's link blue. Any other colour (an icon, a fill, a border) is none.
     A screenshot taken on Windows draws text with ClearType: the edges of a grey
     letter come out orange on one side and blue on the other. Those edges are
     grey again when taken with the pixels beside them, so the colour is judged
     on the pixel and its two neighbours, the darkness on the pixel alone. A dark
     colour (the house icon) is never a letter's edge, and goes. */
  function inkAt(img, x, y) {
    const [r, g, b] = px(img, x, y);
    const own = inkOf(r, g, b);
    if (own > 0 || x === 0 || x === img.width - 1) return own;
    const [r0, g0, b0] = px(img, x - 1, y), [r2, g2, b2] = px(img, x + 1, y);
    // beside a dark colour (the house icon) it is the icon's edge, not a letter's
    const darkColour = (r, g, b) => (r + g + b) / 3 < 80 && Math.max(r, g, b) - Math.min(r, g, b) >= 28;
    if (darkColour(r0, g0, b0) || darkColour(r2, g2, b2)) return 0;
    const R = (r0 + r + r2) / 3, G = (g0 + g + g2) / 3, B = (b0 + b + b2) / 3;
    const lum = (r + g + b) / 3;
    if (lum < 80) return 0;
    if (Math.max(R, G, B) - Math.min(R, G, B) < 28 || isBlue(R, G, B)) {
      return Math.max(0, Math.min(1, (215 - lum) / 110));
    }
    return 0;
  }

  /* The portal's link blue, the lighter blues ClearType draws its edges in, and
     the navy a phone's zoomed-out screenshot turns it into, (96, 96, 150): bluer
     than red and green by a clear margin, down to the near-black navy of a dark
     mode turned back (10, 10, 90). The light blue of the header's fill
     (220, 240, 250) isn't, nor is the house icon's dark (0, 28, 47). */
  const isBlue = (r, g, b) => b > 60 && b - Math.max(r, g) >= 25;

  function inkOf(r, g, b) {
    const hi = Math.max(r, g, b), lo = Math.min(r, g, b);
    /* near-black navy, red and green alike (0, 0, 32): the course's blue in a dark
       mode turned back. The house icon's dark has more green than red (0, 28, 47) */
    if ((r + g + b) / 3 < 70 && b - Math.max(r, g) >= 20 && Math.abs(r - g) < 12) return 1;
    if (hi - lo < 28) return Math.max(0, Math.min(1, (215 - (r + g + b) / 3) / 110));   // grey
    // blue: as dark as it is, or as blue (a bright blue is light, but it is ink)
    if (isBlue(r, g, b)) return Math.max(0, Math.min(1, Math.max((b - r) / 160, (215 - (r + g + b) / 3) / 110)));
    return 0;
  }

  const timeOf = (s) => {
    const m = /^(\d{1,2})[:.](\d{2})$/.exec(s);
    return m && +m[1] < 24 && +m[2] < 60 ? `${m[1].padStart(2, "0")}:${m[2]}` : null;
  };
  const minutes = (t) => +t.slice(0, 2) * 60 + +t.slice(3);
  const hhmm = (n) => `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;

  /* The table's cells out of the OCR words: which column is which day (from the
     header, or Mo..Sa in order), which row is which hour (from the times read in
     the first column; an hour the OCR missed is filled in from its neighbours,
     as the portal's rows are an hour apart), and what each cell says. */
  function readTable(words, grid, scale = 1) {
    const ws = words.map((w) => ({
      text: String(w.text || "").trim(),
      x: (w.bbox.x0 + w.bbox.x1) / 2 / scale, y: (w.bbox.y0 + w.bbox.y1) / 2 / scale,
      top: w.bbox.y0 / scale, left: w.bbox.x0 / scale,
    })).filter((w) => w.text);
    const { xs, ys } = grid;
    const colOf = (x) => xs.findIndex((v, i) => i < xs.length - 1 && x > v && x < xs[i + 1]);
    const rowOf = (y) => ys.findIndex((v, i) => i < ys.length - 1 && y > v && y < ys[i + 1]);

    /* the header row: the one where most of the day names are. An icon's crumbs
       read as "mo" down in the table don't make another header */
    const named = ws.map((w) => ({ w, key: w.text.toLowerCase().replace(/[^a-z]/g, "") }))
      .filter(({ w, key }) => key in DAY_KEYS && colOf(w.x) > 0 && w.text.length <= 4);
    const perRow = {};
    named.forEach(({ w }) => { perRow[rowOf(w.y)] = (perRow[rowOf(w.y)] || 0) + 1; });
    const headerRow = named.length
      ? +Object.keys(perRow).sort((a, b) => perRow[b] - perRow[a] || a - b)[0] : -1;
    const days = {};
    named.filter(({ w }) => rowOf(w.y) === headerRow).forEach(({ w, key }) => { days[colOf(w.x)] = DAY_KEYS[key]; });
    const nCols = xs.length - 1;
    if (Object.keys(days).length < 2) {
      // no header read: the columns after the hours are Monday onwards
      for (let c = 1; c < nCols; c++) days[c] = c - 1;
    } else {
      // a day the OCR missed sits between the ones it read
      for (let c = 1; c < nCols; c++) {
        if (days[c] == null && days[c - 1] != null) days[c] = days[c - 1] + 1;
      }
      // and one before the first read (Monday's "Mo" read as "Ma")
      for (let c = nCols - 2; c >= 1; c--) {
        if (days[c] == null && days[c + 1] != null && days[c + 1] > 0) days[c] = days[c + 1] - 1;
      }
    }

    // the hours: each row's first time is its start, the second its end
    const rows = [];
    for (let r = headerRow + 1; r < ys.length - 1; r++) {
      const times = ws.filter((w) => colOf(w.x) === 0 && rowOf(w.y) === r)
        .sort((a, b) => a.y - b.y).map((w) => timeOf(w.text)).filter(Boolean);
      rows.push({ r, start: times[0] || null, end: times[1] || null });
    }
    const known = rows.filter((row) => row.start);
    if (!known.length) return { classes: [], problem: /* i18n */ "Couldn't read the hours in the first column." };
    /* The rows are an hour apart, so one offset fits them all: the one most of
       the times that were read agree on. A time read wrong ("1:30" for 11:30)
       is outvoted, and an hour the OCR missed is filled in. */
    const offset = mode(rows.filter((row) => row.start).map((row) => minutes(row.start) - rows.indexOf(row) * 60));
    const len = (() => {
      const pairs = rows.filter((row) => row.start && row.end).map((row) => minutes(row.end) - minutes(row.start))
        .filter((n) => n > 0 && n <= 60);
      return pairs.length ? mode(pairs) : 50;
    })();
    rows.forEach((row, i) => {
      row.start = hhmm(offset + i * 60);
      row.end = hhmm(offset + i * 60 + len);
    });

    // each cell: its words in reading order, then what they say. Two words are on
    // one line when their middles are closer than a fifth of a row: a cell's two
    // lines are about half a row apart, whatever the screenshot's size, and a
    // word read a little high or low ("321" under "INF") stays on its line
    const heights = ys.slice(1).map((y, i) => y - ys[i]).sort((a, b) => a - b);
    const tol = Math.max(3, Math.min(24, heights[heights.length >> 1] / 5));
    const cells = [];
    for (const row of rows) {
      for (let c = 1; c < nCols; c++) {
        if (days[c] == null) continue;
        const inCell = ws.filter((w) => colOf(w.x) === c && rowOf(w.y) === row.r);
        if (!inCell.length) continue;
        const parsed = parseCell(lines(inCell, tol));
        if (parsed) cells.push({ ...parsed, day: days[c], start: row.start, end: row.end, row: row.r });
      }
    }
    return { classes: merge(agree(cells)), lastHour: rows[rows.length - 1].start, problem: null };
  }

  function mode(list) {
    const n = {};
    list.forEach((v) => { n[v] = (n[v] || 0) + 1; });
    return +Object.keys(n).sort((a, b) => n[b] - n[a])[0];
  }

  // a cell's words as lines of text, top to bottom
  function lines(words, tol = 6) {
    const sorted = [...words].sort((a, b) => a.top - b.top);
    const out = [];
    for (const w of sorted) {
      const line = out.find((l) => Math.abs(l.y - w.y) < tol);
      if (line) line.words.push(w); else out.push({ y: w.y, words: [w] });
    }
    return out.sort((a, b) => a.y - b.y)
      // in a line, words in order of where they start: an icon's crumb is read
      // with a box as wide as the room after it, and its middle is past the room's I
      .map((l) => l.words.sort((a, b) => (a.left ?? a.x) - (b.left ?? b.x)).map((w) => w.text).join(" "));
  }

  /* "INF 304 [04-P]" and ": F202" -> the course, its group and the room. The OCR
     mixes up look-alike characters, so they are put right where the place in the
     text says which one it must be: letters in a course code, digits after it. */
  function parseCell(textLines) {
    const text = textLines.join("\n");
    const course = /([A-Za-z0-9]{2,4})\s*[-_]?\s*([0-9OoIlSZB]{3}[A-Za-z]?)\b/.exec(text);
    if (!course) return null;
    const code = toLetters(course[1]);
    if (!/^[A-Z]{2,4}$/.test(code)) return null;
    const number = toDigits(course[2].slice(0, 3)) + course[2].slice(3).toUpperCase();
    const group = /[\[({]\s*([0-9OoIil|]{1,2})\s*[-–—~.,_]?\s*([A-Za-z0-9?]{1,2})\s*[\])}]?/.exec(text);
    let section = null;
    if (group) {
      /* the portal's groups end in P (practice) or N (lecture). The closing bracket
         is often read as one more letter ("12-NI", "03-PI"), and goes; a 7, a ?, an
         F or an R is a P read badly */
      const kind = (group[2].toUpperCase().replace(/(.)[I1L|\]]$/, "$1").slice(0, 1))
        .replace(/^[7?FR]$/, "P").replace(/^[^PNL]$/, "");
      section = `${toDigits(group[1]).padStart(2, "0")}${kind ? "-" + kind : ""}`;
    }
    // the room is on the line after the course
    const after = textLines.slice(textLines.findIndex((l) => course[0] && l.includes(course[1])) + 1).join(" ");
    const room = roomOf(after);
    return { subject: `${code} ${number}`, section, room };
  }

  const toLetters = (s) => s.toUpperCase().replace(/0/g, "O").replace(/1/g, "I").replace(/5/g, "S")
    .replace(/8/g, "B").replace(/2/g, "Z");
  const toDigits = (s) => s.replace(/[Oo]/g, "0").replace(/[Iil|]/g, "1").replace(/S/g, "5")
    .replace(/Z/g, "2").replace(/B/g, "8");

  /* The room line: whatever the house icon left behind, a colon, then the room,
     or two rooms for a hall with two numbers ("I 110, I 111"): the first is
     enough to find it. The text is kept as read; the server matches it against
     the room directory, look-alike characters and icon crumbs included. */
  function roomOf(line) {
    /* Block I is one stroke: it is often read as "|", "]", "[" or "!", and that
       is kept as the I it is, not wiped with the crumbs before it ("| 301") */
    // the room is after the colon; or before it, when the colon was read a little
    // lower than the room and came after it ("F305 5:")
    const afterColon = line.replace(/^[^:]*:\s*/, "");
    let clean = (afterColon.trim() ? afterColon : line.replace(/:[^:]*$/, "")).replace(/^[|\]\[!]\s*(?=\d{3})/, "I ")
      .replace(/^[^A-Za-z0-9]+/, "").trim();
    // the house icon's crumbs read as a short word before the room ("nr F202",
    // "mo 1110"): gone; a stroke at the end of one, or on its own, right before
    // the number is block I ("ri] 301", "al 202", "a1 301", "1 301")
    let room = clean.replace(/^(?:\S*[^\d\s])?[|\]\[!lIi1]\s*(?=\d{3}(?!\d))/, "I ");
    while (/^\S{1,3}\s+\S/.test(room) && !/^[A-J1|]\s?\d{3}/i.test(room) && !/^VR\b/i.test(room)) {
      room = room.replace(/^\S{1,3}\s+/, "");
    }
    clean = room;
    // an online room, whatever crumbs came before it ("fn VR 93")
    const online = /\bVR ?\d{1,3}\b/i.exec(clean);
    if (online) return online[0].toUpperCase();
    // the comma between two rooms is often read as a dot ("I 110. I 111")
    return clean.split(/[,;.]/)[0].trim().replace(/\s+/g, " ");
  }

  /* One course is written the same way all over the table, so a code read short
     in one cell ("NF 321") is put right by the same course read whole in another
     ("INF 321"): of the codes with one number, a code inside a longer one is that one. */
  function agree(cells) {
    const byNumber = {};
    for (const c of cells) {
      const [code, number] = c.subject.split(" ");
      const seen = (byNumber[number] ||= {});
      seen[code] = (seen[code] || 0) + 1;
    }
    return cells.map((c) => {
      const [code, number] = c.subject.split(" ");
      const seen = byNumber[number];
      const whole = Object.keys(seen).filter((k) => k !== code && k.includes(code))
        .sort((a, b) => b.length - a.length)[0];
      if (whole) return { ...c, subject: `${whole} ${number}` };
      /* or a letter read wrong ("INK 451", "INE 376" by "INF 451" twice): of the
         codes with one number, one or two letters off one read more often is that one */
      const likelier = Object.keys(seen).filter((k) => k !== code && seen[k] > seen[code] && apart(k, code) <= 2)
        .sort((a, b) => seen[b] - seen[a])[0];
      return likelier ? { ...c, subject: `${likelier} ${number}` } : c;
    }).map((c, _, all) => {
      /* and over the whole table: a department's code is on many of its cells.
         "INK" four times by "INF" six times, one letter apart, is "INF" */
      const n = {};
      all.forEach((d) => { const k = d.subject.split(" ")[0]; n[k] = (n[k] || 0) + 1; });
      const [code, number] = c.subject.split(" ");
      const likelier = Object.keys(n).filter((k) => k.length === code.length && n[k] > n[code] && apart(k, code) === 1)
        .sort((a, b) => n[b] - n[a])[0];
      return likelier ? { ...c, subject: `${likelier} ${number}` } : c;
    }).map((c, _, all) => {
      /* and a digit of the number: the same code, group and room as cells with a
         number one digit off, read more often ("INF 324" by "INF 321" twice), is that course */
      if (!c.section || !realRoom(c.room)) return c;
      const [code, number] = c.subject.split(" ");
      const n = {};
      all.forEach((d) => {
        const [k, num] = d.subject.split(" ");
        if (k === code && d.section === c.section && realRoom(d.room) && alike(d.room, c.room)) n[num] = (n[num] || 0) + 1;
      });
      const likelier = Object.keys(n).filter((k) => k.length === number.length && n[k] > n[number] && apart(k, number) === 1)
        .sort((a, b) => n[b] - n[a])[0];
      return likelier ? { ...c, subject: `${code} ${likelier}` } : c;
    });
  }

  // how many letters to change, add or take away to make one word the other
  function apart(a, b) {
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
      const row = [i];
      for (let j = 1; j <= b.length; j++) {
        row[j] = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      }
      prev = row;
    }
    return prev[b.length];
  }

  /* rooms as the eye sees them: "I 110" and "1110" are the same writing, the
     house icon's crumbs before it ("e 1301") aside, and a hall's two rooms read
     without the comma ("11101111") start with the first */
  const looks = (r) => {
    const s = r.toUpperCase().replace(/\s+/g, "").replace(/[IL|]/g, "1").replace(/O/g, "0");
    return (/[A-Z]?\d{3,}/.exec(s) || [s])[0];
  };
  const alike = (a, b) => {
    const [p, q] = [looks(a), looks(b)].sort((x, y) => x.length - y.length);
    return p === q || (p.length >= 3 && (q.startsWith(p) || q.endsWith(p)));
  };
  // a room with no digit in it is what an icon left, not a room
  const realRoom = (r) => /\d/.test(r || "");

  /* An hour cell after an hour cell of the same course, group and room is one
     class that runs over both: INF 376 at 09:30 and at 10:30 is 09:30–11:20. */
  function merge(cells) {
    // a group or a room the OCR missed in one of the two hours doesn't part them
    const same = (a, b) => a.day === b.day && a.subject === b.subject
      && (!a.section || !b.section || a.section === b.section)
      && (!realRoom(a.room) || !realRoom(b.room) || alike(a.room, b.room));
    const sorted = [...cells].sort((a, b) => a.day - b.day || a.row - b.row);
    const out = [];
    for (const c of sorted) {
      const last = out[out.length - 1];
      if (last && same(last, c) && last.lastRow === c.row - 1) {
        last.end = c.end;
        last.lastRow = c.row;
        last.section ||= c.section;
        if (!realRoom(last.room)) last.room = c.room;
      } else {
        out.push({ ...c, lastRow: c.row });
      }
    }
    return out.map(({ row, lastRow, ...c }) => c);
  }

  /* A screenshot of the portal in a dark mode (Samsung Internet's, a dark-mode
     extension) has its light and dark swapped and its colours kept: the paper is
     black, the yellow lines a dark gold. Swapped back, lightness for lightness,
     it is the portal as drawn. A picture that is mostly light is left as it is. */
  function undark(img) {
    const { data } = img;
    let sum = 0, n = 0;
    for (let i = 0; i < data.length; i += 4 * 7) { sum += data[i] + data[i + 1] + data[i + 2]; n += 3; }
    if (sum / n >= 110) return img;
    const out = new Uint8ClampedArray(data.length);
    for (let i = 0; i < data.length; i += 4) {
      const r = data[i], g = data[i + 1], b = data[i + 2];
      // the lightness (max + min) / 2 mirrored, hue and saturation kept
      const shift = 255 - Math.max(r, g, b) - Math.min(r, g, b);
      out[i] = r + shift; out[i + 1] = g + shift; out[i + 2] = b + shift; out[i + 3] = 255;
    }
    return { width: img.width, height: img.height, data: out };
  }

  // a part of a picture, as a picture of its own
  function crop(img, x0, y0, w, h) {
    const data = new Uint8ClampedArray(w * h * 4);
    for (let y = 0; y < h; y++) {
      const from = ((y + y0) * img.width + x0) * 4;
      data.set(img.data.subarray(from, from + w * 4), y * w * 4);
    }
    return { width: w, height: h, data };
  }

  /* Whether the table runs off the picture: its column borders go on past its
     last row's line to the bottom edge (a phone held sideways), or its row
     borders past its last column to the right edge. */
  function runsOff(img, grid) {
    const { width: w, height: h } = img;
    const { xs, ys } = grid;
    const on = (x, y, across) => isLine(px(img, x, y), (k) => {
      const X = across ? x + k : x, Y = across ? y : y + k;
      return X >= 0 && X < w && Y >= 0 && Y < h ? px(img, X, Y) : null;
    });
    const share = (xs0, from, to, vertical) => {
      if (to - from < 4) return 0;
      let hit = 0, n = 0;
      for (const v of xs0) {
        for (let t = from; t < to; t++) {
          const x = Math.round(vertical ? v : t), y = Math.round(vertical ? t : v);
          // the border may be a pixel either side of where it was found
          if ([-1, 0, 1].some((d) => (vertical ? on(x + d, y, true) : on(x, y + d, false)))) hit++;
          n++;
        }
      }
      return hit / n;
    };
    const inner = (list) => list.slice(1, -1);
    const down = share(inner(xs), Math.ceil(ys[ys.length - 1]) + 3, h, true);
    const right = share(inner(ys), Math.ceil(xs[xs.length - 1]) + 3, w, false);
    return down > 0.6 || right > 0.6;
  }

  /* Classes back from the server, which knows its rooms (`room_value`, `on_campus`):
     a class that ends and one that starts after the break, the same course in the
     same room, are one. A room the server didn't know is the same as one it did
     when its number is the end of that room's ("a 202" and I202). */
  function join(rows) {
    const mins = (t) => +t.slice(0, 2) * 60 + +t.slice(3);
    const digits = (r) => (String(r || "").match(/\d{3}/) || [""])[0];
    const sameRoom = (a, b) => a.room_value === b.room_value
      || (a.on_campus !== b.on_campus && digits(a.room_value) && digits(a.room_value) === digits(b.room_value));
    const sorted = [...rows].sort((a, b) => a.day - b.day || mins(a.start) - mins(b.start));
    const out = [];
    for (const c of sorted) {
      const last = out[out.length - 1];
      const gap = last ? mins(c.start) - mins(last.end) : -1;
      if (last && last.day === c.day && last.subject === c.subject && gap >= 0 && gap <= 15
          && (!last.section || !c.section || last.section === c.section) && sameRoom(last, c)) {
        last.end = c.end;
        last.section ||= c.section;
        if (!last.on_campus && c.on_campus) Object.assign(last, { room: c.room, room_value: c.room_value, where: c.where, on_campus: true, keep: c.keep });
      } else {
        out.push({ ...c });
      }
    }
    return out;
  }

  /* How good a reading is, to tell two readings of one picture apart: a class
     with a room that looks like one (a block letter and three digits, or an
     online room) counts, its group a little; one whose room is a jumble counts
     against. A class split in two by a misread counts for no more than whole. */
  function score(classes) {
    const roomish = (r) => /^(?:[A-J] ?\d{3}|VR ?\d{1,3})$/i.test((r || "").trim());
    return classes.reduce((n, c) => n + (roomish(c.room) ? 2 : -0.5) + (c.section ? 0.5 : 0), 0);
  }

  const api = { findGrid, prepare, inkMap, undark, crop, readTable, parseCell, roomOf, merge, agree, join, runsOff, score };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.ScheduleOCR = api;
})(typeof self !== "undefined" ? self : this);
