function repeated(value) { return value + 1; }
function repeated(value) { return value + 2; }
function shapeOne(value) {
  const adjusted = value + 1;
  const result = adjusted * 2;
  return result;
}
function shapeTwo(value) {
  const adjusted = value + 1;
  const result = adjusted * 2;
  return result;
}
function orphan(value) { return value; }
function target(value) { return value + 1; }
function wrapper(value) { return target(value); }
