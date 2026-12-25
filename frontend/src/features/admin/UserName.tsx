/** A person in a log: the user name, and beside it the number, which is all there is when nobody knows the name any more. */
export function UserName({ id, name }: { id: number | string; name: string | null }) {
  if (name === null) return `User ${id}`
  return (
    <>
      {name} <span className="whitespace-nowrap text-muted">(user {id})</span>
    </>
  )
}
