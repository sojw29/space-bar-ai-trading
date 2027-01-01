// Metres, +y up, yaw about +y from +z. This module has no clock or event source.
// Only a caller with actual meeting evidence should advance progress from zero.
export const names = Object.freeze([
  "ATLAS", "NOVA", "CHART", "WHALE", "PULSE", "QUANT", "FLOW", "HUNTER",
  "STRATEGY", "SHIELD", "DEVIL", "EXECUTOR", "AUDITOR", "MEMORY", "SECRETARY"
]);
export const room = Object.freeze({
  halfSize: 10.2, tableRadius: 3.4, personRadius: 0.33, personHeight: 1.6,
  seatExit: 0.64, turnRadius: 0.18
});
// The backrest centre sits at local z = -backOffset. Keep the sides open.
export const chair = Object.freeze({
  width: 0.54, depth: 0.50, seatHeight: 0.43, backOffset: 0.40, backDepth: 0.08
});

export function validateRoster(roster) {
  if (!Array.isArray(roster) || roster.length !== 15 || new Set(roster).size !== 15 ||
      names.some(name => !roster.includes(name))) {
    throw new RangeError("INVALID_RESEARCH_ROSTER");
  }
  return true;
}

// Group neighbouring desks by zone, without changing the public role order.
const groups = [
  ["중앙 트레이딩룸", "ATLAS", "HUNTER"],
  ["시장 분석실", "NOVA", "CHART", "WHALE", "PULSE", "FLOW"],
  ["퀀트 연구실", "QUANT", "STRATEGY"],
  ["리스크 관리실", "SHIELD", "DEVIL"],
  ["모의매매 관제실", "EXECUTOR"],
  ["성과 분석실", "AUDITOR"],
  ["데이터 서버실", "MEMORY"],
  ["브리핑 공간", "SECRETARY"]
];
const seats = groups.flatMap(([zone, ...roles]) => roles.map(name => ({name, zone})));
validateRoster(seats.map(s => s.name));

const PI = Math.PI;
const HOME = 7.8, MEETING = 4.15;
const SIDE = room.seatExit, TURN = room.turnRadius;
const QUARTER = PI * TURN / 2;
const HALF = SIDE + QUARTER + (HOME - MEETING)/2 - TURN;

// Local radial coordinate r increases outwards. All participants use positive
// tangent t to leave either chair, never borrowing a neighbouring lane.
function position(angle, r, t = 0) {
  return {
    x: r * Math.sin(angle) + t * Math.cos(angle),
    z: r * Math.cos(angle) - t * Math.sin(angle)
  };
}

export const stations = Object.freeze(names.map(name => {
  const index = seats.findIndex(seat => seat.name === name);
  const yaw = PI - index * 2 * PI / seats.length;
  return Object.freeze({
    name, zone: seats[index].zone,
    desk: Object.freeze({...position(yaw, 8.65), yaw, width: 1.9, depth: 0.82}),
    home: Object.freeze({...position(yaw, HOME), yaw}),
    meeting: Object.freeze({...position(yaw, MEETING), yaw: yaw + PI})
  });
}));
const byName = new Map(stations.map(s => [s.name, s]));
const smooth = t => t*t*(3 - 2*t);

// Coordinates depend only on progress, including on a mid-route reversal.
// Decrease progress and set reverse for the return. Pause by retaining the
// previous progress. Reduced motion snaps to the nearer endpoint.
export function pose(name, progress = 0, {reverse = false, reducedMotion = false, paused = false} = {}) {
  const station = byName.get(name);
  if (!station) throw new RangeError("UNKNOWN_RESEARCH_ROLE");
  if (!Number.isFinite(progress) || progress < 0 || progress > 1) {
    throw new RangeError("INVALID_RESEARCH_PROGRESS");
  }
  if (reducedMotion) progress = progress < 0.5 ? 0 : 1;
  if (progress === 0 || progress === 1) {
    const seat = progress ? station.meeting : station.home;
    return {...seat, seated: 1, walking: false, progress,
            zone: progress ? "투자위원회 회의실" : station.zone};
  }

  // Mirror one half of the route. Ease away from the seat sideways, follow
  // a tangent quarter circle, then walk straight in the radial aisle. Both
  // straight sections meet the circular arc with matching position and yaw.
  const nearHome = progress <= 0.5;
  const distance = 2 * HALF * smooth(nearHome ? progress : 1-progress);
  const turn = Math.max(0, Math.min(PI/2, (distance-SIDE)/TURN));
  const tangent = Math.min(SIDE, distance) + TURN * Math.sin(turn);
  const travel = TURN * (1-Math.cos(turn)) + Math.max(0, distance-SIDE-QUARTER);
  const radius = nearHome ? HOME-travel : MEETING+travel;
  const standing = smooth(Math.min(1, distance/SIDE));
  const yaw = (nearHome ? station.home.yaw + turn : station.meeting.yaw - turn)
              + (reverse ? -1 : 1) * standing * PI/2;
  return {...position(station.home.yaw, radius, tangent), yaw,
          seated: 1-standing, walking: !paused && distance >= SIDE,
          zone: "이동 통로", progress};
}
