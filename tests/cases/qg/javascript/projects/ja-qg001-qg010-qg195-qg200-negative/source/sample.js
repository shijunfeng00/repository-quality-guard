function first(value) { return value + 1; }
function second(value) { return value + 2; }
function shapeOne(value) {
  const adjusted = value + 1;
  const result = adjusted * 2;
  return result;
}
function shapeTwo(value) {
  const adjusted = value - 2;
  const result = adjusted / 3;
  return result;
}
function helper(value) { return value + 1; }
function callerOne(value) { const next = helper(value + 1); return next + 1; }
function callerTwo(value) { const next = helper(value + 2); return next + 2; }
function target(value) { return value + 1; }
function wrapper(value) { const result = target(value); return result + 1; }
function useAll(value) {
  helper(value); helper(value);
  callerOne(value); callerOne(value);
  callerTwo(value); callerTwo(value);
  shapeOne(value); shapeOne(value);
  shapeTwo(value); shapeTwo(value);
  target(value); target(value);
  wrapper(value); wrapper(value);
  first(value); first(value); second(value); second(value);
  return value;
}
