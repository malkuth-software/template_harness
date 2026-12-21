// Function objects, and the names the rule leaves alone: members, operators,
// friends, detail and anonymous namespaces, C linkage, and anything outside
// namespace stxlib.
namespace stxlib {

struct doubled_t final {
    int operator()(const int value) const { return value * 2; }
    int operator()(const int value, const int times) const { return value * times; }
};
inline constexpr doubled_t doubled{};

template <typename Byte>
struct view_t final {
    template <typename Object>
    Byte* operator()(Object* const object) const {
        Byte* const bytes = reinterpret_cast<Byte*>(object);
        return bytes;
    }
};
template <typename Byte>
inline constexpr view_t<Byte> view{};

struct Pair final {
    int left;
    int right;
    int sum() const { return left + right; }
    friend bool operator==(const Pair& a, const Pair& b) { return a.left == b.left && a.right == b.right; }
    friend int spread(const Pair& pair) { return pair.right - pair.left; }
};
bool operator<(const Pair& a, const Pair& b);

namespace detail {
int helper(int value);
} // namespace detail

namespace {
int local(const int value) { return value; }
} // namespace

extern "C" int stxlib_entry(int value);

} // namespace stxlib

int outside(int value);

namespace other {
int also(int value);
} // namespace other
