// Rounded 24-point line icons. Size and color come from the control.
const paths = {
  cloud: "M6 19a5 5 0 0 1-.7-9.95 7 7 0 0 1 13.6 1.6A4.25 4.25 0 0 1 18 19Z",
  desk: "M3 6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3ZM3 10h18M11 10v11",
  folder: "M3 7a3 3 0 0 1 3-3h4l3 3h5a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3ZM3 10h18",
  timeline: "M6 7v10M4 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0M4 19a2 2 0 1 0 4 0 2 2 0 1 0-4 0M12 5h8M12 10h5M12 19h8",
  info: "M12 11v6M12 7h.01M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0",
  calendar: "M6 5h12a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3ZM8 3v4m8-4v4M3 10h18M8 15h3",
  write: "M4 5h8M4 10h6M4 15h4M4 20h15M12 14l7-7 2 2-7 7-3 1Z",
  layers: "M2 8l10-5 10 5-10 5Zm1 5 9 4.5 9-4.5M3 17l9 4.5 9-4.5",

  sidebar: "M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 4v16",
  compose: "M12 4H6a3 3 0 0 0-3 3v11a3 3 0 0 0 3 3h11a3 3 0 0 0 3-3v-6M10 11 18 3a2.12 2.12 0 0 1 3 3l-8 8-4 1zM17 4l3 3",
  search: "M17 10.5a6.9 6.9 0 1 1-13.8 0 6.9 6.9 0 1 1 13.8 0Zm-2 5 6 6",
  book: "M12 6c-3-2.2-6.5-2.3-10-1v14c3.5-1.3 7-1.2 10 1 3-2.2 6.5-2.3 10-1V5c-3.5-1.3-7-1.2-10 1Zm0 0v14",
  left: "m15 6-6 6 6 6",
  books: "M3.5 4v16M8 4v16M12 7v13M16 4l4.5 15.5",
  download: "M12 3v12m-5-5 5 5 5-5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3",
  upload: "M12 15V3m-5 5 5-5 5 5M4 14v4a2.5 2.5 0 0 0 2.5 2.5h11A2.5 2.5 0 0 0 20 18v-4",
  file: "M5 5a2 2 0 0 1 2-2h7l5 5v11a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2ZM14 3v5h5M9 12h6m-6 4h4",
  chat: "M21 11.4c0 4.4-4 7.9-9 7.9a10.3 10.3 0 0 1-3.5-.6L4 20l1.1-4C3.8 14.7 3 13.1 3 11.4c0-4.4 4-7.9 9-7.9s9 3.5 9 7.9Z",
  trash: "M3.5 6h17M9 6V3h6v3m3.5 0-.9 13a2 2 0 0 1-2 2H8.4a2 2 0 0 1-2-2L5.5 6M10 10v7m4-7v7",
  copy: "M11 9h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2Zm4-4a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2",
  check: "m5 12 4.5 4.5L19 7", close: "M6 6l12 12M6 18 18 6", plus: "M5 12h14M12 5v14",
  right: "m9 6 6 6-6 6", down: "m6 9 6 6 6-6", send: "M12 20V4M5 11l7-7 7 7",
  diagonal: "M5 19 18 6M7 6h11v11", bottom: "M12 4v16M5 13l7 7 7-7",
  moon: "M21 13A9.2 9.2 0 0 1 11 3a9 9 0 1 0 10 10Z",
  sun: "M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4",
  settings: "M3 7h3m6 0h9M3 17h9m6 0h3M12 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm6 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
  restart: "M4 10a8 8 0 1 1 1 7M4 4v6h6",
  spark: "M10 4c-1 6-2 7-8 8.5 6 1.5 7 2.5 8 8.5 1.5-6 2.5-7 8-8.5C12.5 11 11.5 10 10 4ZM19 2v6m-3-3h6",
  film: "M3 11h18v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 11l-.7-3.7a1.5 1.5 0 0 1 1.2-1.8L18 2.6a1.5 1.5 0 0 1 1.8 1.2l.7 3.7L3 11Zm4-6 4 4m2-5 4 4",
  chart: "M3 20h18M5 16v-5m7 5V4m7 12V8",
  graph: "M3 3v16a2 2 0 0 0 2 2h16M7 14l4-5 3 3 7-8m-5 0h5v5",
  bank: "M2 9l10-6 10 6Zm3 3v6m4.7-6v6m4.6-6v6m4.7-6v6M3 21h18",
  chip: "M7 5h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM9 9h6v6H9ZM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
};

export default function Icon({ name, size = 20, ...props }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...props}>
      <path d={paths[name]} />
    </svg>
  );
}
