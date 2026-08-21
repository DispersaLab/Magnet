#[cfg(feature = "dhat-heap")]
#[global_allocator]
static ALLOC: dhat::Alloc = dhat::Alloc;

// Only one #[global_allocator] may exist per binary, so the allocator-based
// profiling modes are mutually exclusive.
#[cfg(all(feature = "memory-profiling", feature = "dhat-heap"))]
compile_error!(
    "`memory-profiling` and `dhat-heap` are mutually exclusive: both install a global allocator"
);
#[cfg(all(feature = "memory-profiling", feature = "hotpath"))]
compile_error!(
    "`memory-profiling` and `hotpath` are mutually exclusive: both install a global allocator"
);

#[cfg(all(
    feature = "memory-profiling",
    not(feature = "dhat-heap"),
    not(feature = "hotpath")
))]
#[global_allocator]
static JEMALLOC: tikv_jemallocator::Jemalloc = tikv_jemallocator::Jemalloc;
