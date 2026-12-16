// FBX preview adapter. ufbx 0.17.1, upstream commit 6ca5309972f03625e6990f3084ff4c1cc55a09b6.
// Send triangles in world space to the viewer. Never follow external media paths.
#include "ufbx/ufbx.h"
#include <io.h>
#include <fcntl.h>
#include <cstdio>
#include <cstdint>
#include <vector>
#include <cmath>
#include <limits>

static void write_data(const void *p, size_t n) {
    if (n && fwrite(p, 1, n, stdout) != n) exit(3);
}
static void u32(uint32_t v) { write_data(&v,4); }
static void name(ufbx_string s) {
    if (s.length > 65535) exit(4);
    u32((uint32_t)s.length);
    write_data(s.data,s.length);
}
int wmain(int argc, wchar_t **argv) {
    if (argc != 2) return 1;
    auto file = _wfopen(argv[1],L"rb");
    if (!file) return 2;
    ufbx_load_opts opts{};
    opts.target_axes = ufbx_axes_right_handed_y_up;
    opts.generate_missing_normals = true;
    opts.load_external_files = false;
    opts.ignore_animation = true;
    opts.temp_allocator.memory_limit = 768ull << 20;
    opts.result_allocator.memory_limit = 1536ull << 20;
    ufbx_error error{};
    auto scene = ufbx_load_stdio(file, &opts, &error);
    fclose(file);
    if (!scene) {
        char msg[1024]{};
        ufbx_format_error(msg,sizeof(msg),&error);
        fputs(msg,stderr);
        return 2;
    }
    _setmode(_fileno(stdout), _O_BINARY);
    setvbuf(stdout, nullptr, _IOFBF, 128*1024);
    u32(0x324D524E);
    std::vector<uint32_t> indices;
    size_t total = 0, images = 0;
    for (auto node : scene->nodes) {
        auto m = node->mesh;
        if (!m || !m->num_triangles) continue;
        total += m->num_triangles;
        if (total > 2000000 || m->max_face_triangles > 2000000) {
            fputs("Preview limit: 2 million triangles",stderr);
            return 4;
        }
        indices.resize(m->max_face_triangles*3);
        const auto norm = ufbx_matrix_for_normals(&node->geometry_to_world);
        for (const auto &part : m->material_parts) {
            if (!part.num_triangles) continue;
            u32((uint32_t)part.num_triangles);
            name(node->name.length ? node->name : m->name);
            auto mat = part.index < node->materials.count ? node->materials.data[part.index] : nullptr;
            auto tex = mat ? mat->pbr.base_color.texture : nullptr;
            if (!tex && mat) tex = mat->fbx.diffuse_color.texture;
            name(mat ? mat->name : ufbx_string{});
            name(tex ? (tex->relative_filename.length ? tex->relative_filename : tex->absolute_filename) : ufbx_string{});
            if (tex && tex->content.size && tex->content.size <= (32ull<<20) && images + tex->content.size <= (192ull<<20)) {
                images += tex->content.size;
                u32((uint32_t)tex->content.size);
                write_data(tex->content.data,tex->content.size);
            } else u32(0);
            size_t written = 0;
            for (auto faceIndex : part.face_indices) {
                const auto face = m->faces.data[faceIndex];
                if (face.num_indices<3) continue;
                auto tris = ufbx_triangulate_face(indices.data(),indices.size(),m,face);
                written += tris;
                for (uint32_t i=0;i<tris*3;i++) {
                    auto ix = indices[i];
                    auto v = ufbx_transform_position(&node->geometry_to_world,ufbx_get_vertex_vec3(&m->vertex_position,ix));
                    auto n = ufbx_vec3_normalize(ufbx_transform_direction(&norm,ufbx_get_vertex_vec3(&m->vertex_normal,ix)));
                    auto uv = m->vertex_uv.exists ? ufbx_get_vertex_vec2(&m->vertex_uv,ix) : ufbx_vec2{};
                    float data[] = { (float)v.x,(float)v.y,(float)v.z,(float)n.x,(float)n.y,(float)n.z,(float)uv.x,1.0f-(float)uv.y };
                    for (auto x : data) if (!std::isfinite(x)) return 5;
                    write_data(data,sizeof(data));
                }
            }
            if (written != part.num_triangles) return 6;
        }
    }
    u32(0);
    ufbx_free_scene(scene);
    return 0;
}
