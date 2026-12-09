import Darwin
import Foundation

/// Frees RAM for the model after other apps are frozen.
///
/// Frozen apps keep their memory resident, and under pressure macOS evicts the model's (file-backed) weights
/// before it compresses the frozen apps' memory. So before the model loads, we briefly allocate incompressible
/// memory until the system is under pressure: macOS then compresses/swaps everything idle (the frozen apps,
/// caches). Releasing our allocation leaves that space free for the model. Nothing is quit.
enum MemorySqueeze {
    /// Percentage of memory macOS considers available (0-100).
    static func availableLevel() -> Int {
        var level: Int32 = 0
        var size = MemoryLayout<Int32>.size
        sysctlbyname("kern.memorystatus_level", &level, &size, nil, 0)
        return Int(level)
    }

    /// - Parameters:
    ///   - floor: stop pushing when available memory reaches this percentage (stays well above jetsam levels).
    ///   - maxBytes: never allocate more than this.
    /// - Returns: (available % before, available % after release, bytes pushed out)
    @discardableResult
    static func run(floor: Int = 14, maxBytes: Int = 14 << 30, progress: ((Int) -> Void)? = nil) -> (Int, Int, Int) {
        let before = availableLevel()
        let chunk = 128 << 20
        var chunks: [UnsafeMutableRawPointer] = []
        var total = 0
        while total < maxBytes {
            let level = availableLevel()
            if level <= floor { break }
            guard let p = mmap(nil, chunk, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0),
                  p != MAP_FAILED else { break }
            // Random bytes: the compressor can't shrink them, so they really occupy RAM.
            arc4random_buf(p, chunk)
            chunks.append(p)
            total += chunk
            progress?(total >> 20)
        }
        // Give the compressor/swap a moment to settle, then release everything at once.
        usleep(300_000)
        for p in chunks { munmap(p, chunk) }
        usleep(500_000)
        return (before, availableLevel(), total)
    }
}
