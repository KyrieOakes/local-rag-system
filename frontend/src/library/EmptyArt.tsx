// 空资料库和拖入状态共用的文件夹插图。
export default function EmptyArt() {
  return <svg aria-hidden="true" className="empty-art" viewBox="0 0 222 154" fill="none">
    <defs>
      <linearGradient id="folder" x1="0" y1="0" x2="0.45" y2="1">
        <stop stopColor="#C4ECDD" />
        <stop offset="1" stopColor="#8BCCB7" />
      </linearGradient>
    </defs>
    <ellipse cx="110" cy="133" rx="79" ry="8" fill="#DFEBE7" />
    <path d="M43 51q0-8 8-8h32q6 0 11 7l4 5h58q7 0 7 7l3 65H55q-7 0-7-7z" fill="#418C79" stroke="#327665" />
    <g transform="rotate(-11 96 60)">
      <rect x="62" y="23" width="72" height="84" rx="5" fill="#E4F7EF" stroke="#70AD9F" />
      <path d="M74 36h30M74 43h40M74 50h38" stroke="#A5D5C7" strokeWidth="3" strokeLinecap="round" />
    </g>
    <g transform="rotate(9 119 61)">
      <path d="M88 25q0-5 5-5h47l17 17v67H88z" fill="white" stroke="#75A996" />
      <path d="M140 20v13q0 4 4 4h13" fill="#D9EEE5" stroke="#75A996" />
      <path d="M100 37h21" stroke="#408570" strokeWidth="4" strokeLinecap="round" />
      <path d="M100 47h45M100 54h42M100 61h31" stroke="#BDDCD3" strokeLinecap="round" strokeWidth="3" />
    </g>
    <path d="M53 125l9-47q1-6 7-6h102q8 0 6 8l-10 45q-2 7-9 7H59q-8 0-10-7z" fill="url(#folder)" stroke="#529D87" />
    <path d="M69 76h101" stroke="#E9FBF4" strokeLinecap="round" />
    <path d="M112 111V91m-9 9 9-9 9 9" stroke="#247A63" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" />
    <path d="M34 65v10m-5-5h10M176 30v12m-6-6h12" stroke="#74B69F" strokeWidth="2" strokeLinecap="round" />
    <circle cx="191" cy="84" r="3" fill="#93CAB7" />
    <circle cx="49" cy="30" r="2" fill="#93CAB7" />
  </svg>
}
