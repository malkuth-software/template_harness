namespace stxlib {
int doubled(int value); // expect: HS-function-object
int doubled(int value, int times); // expect: HS-function-object
inline bool is_zero(const int value) { return value == 0; } // expect: HS-function-object
template <typename Value> Value same(const Value value) { return value; } // expect: HS-function-object
} // namespace stxlib

namespace stxlib::text {
bool folded_equal(const char* left, const char* right) noexcept; // expect: HS-function-object
} // namespace stxlib::text

namespace stxlib {
inline namespace v1 {
int versioned(int value); // expect: HS-function-object
} // namespace v1
} // namespace stxlib
