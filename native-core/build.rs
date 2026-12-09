fn main() {
    println!("cargo:rerun-if-changed=cpp/patch_engine.cpp");
    cc::Build::new()
        .cpp(true)
        .file("cpp/patch_engine.cpp")
        .flag_if_supported("-std=c++17")
        .flag_if_supported("/std:c++17")
        .compile("mimicode_patch_cpp");
}
