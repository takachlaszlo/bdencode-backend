# Accofil BDEncode 4.3.20 release notes

- **Dolby Vision FEL:** the picture data in the enhancement layer of dual-layer UHD discs used to be lost. It is now composed into the picture that is encoded, so the profile 8.1 output holds the full picture. Comparison images and VMAF use it as their reference too.
- The composition runs on Vulkan, with Mesa's software driver on hosts without a graphics card. The installer adds both packages it needs (`mesa-vulkan-drivers`, `vs-placebo`).
- Jobs that are already encoding finish unchanged.
