export function ImageSkeleton() {
  return <div className="jx-spaceImages" aria-hidden="true" aria-busy="true">
    {[180, 300, 120, 272, 150, 180].map((width, index) => <span key={index} className="jx-skeletonBlock" style={{ width, height: 168 }} />)}
  </div>;
}
