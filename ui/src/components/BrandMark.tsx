import riftLogo from "../assets/rift.png";

export function BrandMark() {
  return (
    <img
      className="brand-mark"
      src={riftLogo}
      alt=""
      aria-hidden="true"
      width={20}
      height={20}
    />
  );
}
